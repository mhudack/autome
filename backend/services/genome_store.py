"""The one way a genome gets into `variants` (spec §1, §2.3).

Three loaders produce rows — the VCF worker (routers/upload.py), the
`.genome` bundle loader (services/genome_bundle.py) and the array importer
(services/imports/genome_array) — and every one of them writes through
`load_genome` here. Nothing else writes `variants`. What this owns:

  * the per-user advisory lock, so two imports for one person never
    interleave;
  * the `genome_sources` row, so every genome has provenance;
  * the primary-genome rule: whole genome is always primary over an array.
    An array arriving behind WGS writes no `variants` rows — its calls are
    compared with the WGS calls at shared sites and the concordance is stored
    on its (non-primary) source row. Anything else replaces the person's
    genome (delete then copy) and becomes primary, with concordance against
    the genome it replaced when either side is an array;
  * one transaction for the whole replacement (`atomic=True`, the default,
    HUD-133): a failed or cancelled import rolls back and the person keeps
    the genome they had, never a partial one. `atomic=False` (index drop and
    per-batch commits) is for a caller that wants speed over that guarantee;
    none in the repo does. `drop_indexes` only applies there.
    Progress hooks must report on a connection of their own: a commit on
    this one would commit the half-loaded genome.

The connection is a raw psycopg2 connection (`cursor()`, `commit()`,
`rollback()`; the cursor has `execute`, `fetchone`, `fetchall`, `copy_from`),
so the loaders' existing fakes keep working.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from io import StringIO
from . import db_context
from typing import Any, Callable, Iterable, Optional

Log = Callable[[str], None]

WGS_KINDS = ("wgs_vcf", "genome_bundle")

# Dropped and rebuilt around a large COPY. `IF NOT EXISTS` because the
# rebuild also runs from a `finally` after a failed load, when some of them
# may already be back. Matches m258 + m259: user_id-led composite/partial
# indexes replace the dropped `idx_variants_zygosity` and duplicate
# `idx_variants_user` (m103's `ix_variants_user_id` stays untouched).
VARIANT_INDEXES = (
    ("idx_variants_user_chrom_pos", "CREATE INDEX IF NOT EXISTS idx_variants_user_chrom_pos ON variants(user_id, chrom, pos)"),
    ("idx_variants_user_rsid", "CREATE INDEX IF NOT EXISTS idx_variants_user_rsid ON variants(user_id, rsid) WHERE rsid IS NOT NULL"),
    ("idx_variants_rsid", "CREATE INDEX IF NOT EXISTS idx_variants_rsid ON variants(rsid)"),
    ("idx_variants_chrom_pos", "CREATE INDEX IF NOT EXISTS idx_variants_chrom_pos ON variants(chrom, pos)"),
)

# Postgres advisory-lock namespace for "this user's genome is being replaced".
IMPORT_LOCK_NAMESPACE = 0x47454E4F  # "GENO"

# How long a load waits for the lock before refusing (HUD-400). Its other
# holders (an allele-match rebuild, a depth backfill) take seconds; another
# load takes minutes, and waiting that out would hold a connection idle.
IMPORT_LOCK_WAIT_S = 60.0
IMPORT_LOCK_POLL_S = 0.5

# What the person reads when it is still held. The lock is held by another
# import or by work that updates the genome after one, so it names both.
IMPORT_BUSY = "Another import or an update to your genome is still running. Try again in a few minutes."

# Below this, an array and the genome it is compared with are flagged as
# possibly different people (spec §4.7).
CONCORDANCE_MIN = 0.98


class ImportInProgress(ValueError):
    """Another import for the same user holds the variants lock."""


def _lock_key(user_id) -> int:
    try:
        return int(user_id)
    except (TypeError, ValueError):
        import zlib
        return zlib.crc32(str(user_id).encode()) & 0x7FFFFFFF


def acquire_import_lock(cur, user_id, wait: Optional[float] = None) -> None:
    """Take the per-user variants lock on this session, waiting up to `wait`
    seconds (IMPORT_LOCK_WAIT_S) for it, or raise `ImportInProgress`.
    Session-level, so it survives the commits between batches; release it
    with `release_import_lock` on the same cursor. Polled with the try form
    rather than a blocking lock under lock_timeout: a SET LOCAL timeout
    would last for the whole load's transaction."""
    budget = IMPORT_LOCK_WAIT_S if wait is None else wait
    deadline = time.monotonic() + max(0.0, budget)
    while True:
        cur.execute("SELECT pg_try_advisory_lock(%s, %s)", (IMPORT_LOCK_NAMESPACE, _lock_key(user_id)))
        row = cur.fetchone()
        if row and row[0]:
            return
        if time.monotonic() >= deadline:
            raise ImportInProgress(IMPORT_BUSY)
        time.sleep(IMPORT_LOCK_POLL_S)


def release_import_lock(cur, user_id) -> None:
    try:
        cur.execute("SELECT pg_advisory_unlock(%s, %s)", (IMPORT_LOCK_NAMESPACE, _lock_key(user_id)))
    except Exception:  # noqa: BLE001 — the session ending releases it anyway
        pass


@dataclass
class GenomeSource:
    """What is being loaded; becomes the `genome_sources` row."""
    kind: str                               # wgs_vcf | genome_bundle | array
    vendor: Optional[str] = None            # 23andme | ancestry
    chip: Optional[str] = None
    build_in: str = "GRCh38"
    file_sha256: Optional[str] = None
    job_id: Optional[str] = None
    counts: dict = field(default_factory=dict)
    coverage: dict = field(default_factory=dict)
    sex_inferred: Optional[str] = None


@dataclass
class LoadOutcome:
    source_id: Optional[int]
    primary: bool                           # False: an array behind WGS, concordance only
    rows: int                               # rows written to variants
    replaced_kind: Optional[str]            # the primary genome this replaced, if any
    concordance: Optional[dict]
    # Rows outside the positions hidden with APOE: what every stored or
    # reported count says (HUD-109), the same for an ε4/ε4 genome as for
    # an ε3/ε3 one.
    visible_rows: Optional[int] = None


# ------------------------------------------------------------ concordance --

def allele_pair(ref: Optional[str], alt: Optional[str], genotype: Optional[str]) -> Optional[tuple]:
    """The sorted pair of alleles a call says, or None when it says nothing.
    A haploid call reads as homozygous, so a chip's hemizygous `0` meets a
    WGS caller's `0/0`."""
    gt = (genotype or "").replace("|", "/")
    parts = [p for p in gt.split("/") if p not in ("", "False", "True")]
    if not parts or any(p == "." for p in parts):
        return None
    alleles = [ref or ""] + [a for a in (alt or "").split(",") if a and a != "."]
    try:
        idx = [int(p) for p in parts]
    except ValueError:
        return None
    if any(i < 0 or i >= len(alleles) for i in idx):
        return None
    letters = [alleles[i].upper() for i in idx]
    if len(letters) == 1:
        letters = letters * 2
    return tuple(sorted(letters))


def concordance_of(pairs: Iterable[tuple]) -> dict[str, Any]:
    """`pairs` are (chrom, pos, ref_a, alt_a, gt_a, ref_b, alt_b, gt_b) at
    shared positions. Positions with more than one row on a side (a split
    multi-allelic WGS record) are skipped rather than guessed at."""
    by_pos: dict[tuple, list] = {}
    for p in pairs:
        by_pos.setdefault((p[0], int(p[1])), []).append(p)
    compared = agree = skipped = 0
    for rows in by_pos.values():
        if len(rows) != 1:
            skipped += 1
            continue
        _, _, ra, aa, ga, rb, ab, gb = rows[0]
        a, b = allele_pair(ra, aa, ga), allele_pair(rb, ab, gb)
        if a is None or b is None:
            continue
        compared += 1
        agree += int(a == b)
    rate = round(agree / compared, 5) if compared else None
    return {"sites": compared, "agree": agree, "rate": rate, "multi_row_skipped": skipped,
            "sample_mismatch": bool(rate is not None and rate < CONCORDANCE_MIN)}


def _concordance_against_variants(cur, temp_table: str, user_id) -> dict[str, Any]:
    user_id = int(user_id)
    # The positions hidden with APOE are left out for everyone (HUD-109):
    # whether a site there is on both sides depends on the genotype.
    from .disclosure import site_sql
    cur.execute(f"""
        SELECT t.chrom, t.pos, t.ref, t.alt, t.genotype, v.ref, v.alt, v.genotype
        FROM {temp_table} t
        JOIN variants v ON v.user_id = %s AND v.chrom = t.chrom AND v.pos = t.pos
        WHERE NOT COALESCE({site_sql("v", ref=True)}, false)
    """, (user_id,))
    out = concordance_of(cur.fetchall() or [])
    out["apoe_excluded"] = True
    return out


# ------------------------------------------------------------------ load --

def _current_primary(cur, user_id) -> Optional[dict[str, Any]]:
    user_id = int(user_id)
    cur.execute("SELECT id, kind, file_sha256 FROM genome_sources WHERE user_id = %s AND is_primary LIMIT 1",
                (user_id,))
    row = cur.fetchone()
    if row:
        return {"id": row[0], "kind": row[1], "file_sha256": row[2] if len(row) > 2 else None}
    # A genome from before genome_sources: whole genome, by every loader
    # that existed then.
    cur.execute("SELECT 1 FROM variants WHERE user_id = %s LIMIT 1", (user_id,))
    if cur.fetchone():
        return {"id": None, "kind": "wgs_vcf"}
    return None


def _insert_source(cur, user_id, source: GenomeSource) -> Optional[int]:
    user_id = int(user_id)
    if source.file_sha256:
        # The same file again is the same import, not a second one: its
        # earlier row is replaced, so re-importing is idempotent.
        cur.execute("DELETE FROM genome_sources WHERE user_id = %s AND file_sha256 = %s",
                    (user_id, source.file_sha256))
    cur.execute(
        """
        INSERT INTO genome_sources (user_id, kind, vendor, chip, build_in, build_out, file_sha256,
                                    job_id, counts, coverage, sex_inferred, is_primary)
        VALUES (%s, %s, %s, %s, %s, 'GRCh38', %s, %s, %s, %s, %s, FALSE)
        RETURNING id
        """,
        (user_id, source.kind, source.vendor, source.chip, source.build_in, source.file_sha256,
         source.job_id, json.dumps(source.counts), json.dumps(source.coverage), source.sex_inferred))
    row = cur.fetchone()
    return int(row[0]) if row else None


NON_REF = frozenset(("heterozygous", "homozygous_alt", "hemizygous"))


class CallTally:
    """Counts of the rows a load writes, by kind — stored on the source row
    (`genome_sources.call_counts`) so `GET /api/genome/source` reads them
    instead of counting the person's variants on every request (review P1).
    Same definitions as that endpoint's old query."""

    def __init__(self, columns: tuple):
        self.zi = columns.index("zygosity") if "zygosity" in columns else None
        self.gi = columns.index("genotype") if "genotype" in columns else None
        self.loc = tuple(columns.index(c) if c in columns else None for c in ("chrom", "pos", "rsid", "ref"))
        self.rows = self.variant_calls = self.reference_calls = self.no_calls = 0
        # The same counts over the rows at positions hidden with APOE, which
        # every stored count leaves out (HUD-109).
        self.hidden = {"rows": 0, "variant_calls": 0, "reference_calls": 0, "no_calls": 0}

    def add(self, lines: list[str]) -> None:
        from .disclosure import is_apoe_site
        ci, pi, ri, fi = self.loc
        zi, gi = self.zi, self.gi
        for line in lines:
            f = line.split("\t")
            self.rows += 1
            hid = (ci is not None and pi is not None and ci < len(f) and pi < len(f)
                   and is_apoe_site(f[ci], f[pi] if f[pi].isdigit() else None,
                                    f[ri] if ri is not None and ri < len(f) else None,
                                    f[fi] if fi is not None and fi < len(f) else None))
            if hid:
                self.hidden["rows"] += 1
            if zi is None:
                continue
            z = f[zi] if zi < len(f) else ""
            kind = None
            if z in NON_REF:
                self.variant_calls += 1
                kind = "variant_calls"
            elif z == "homozygous_ref":
                self.reference_calls += 1
                kind = "reference_calls"
            if hid and kind:
                self.hidden[kind] += 1
            if z == "missing" or (gi is not None and gi < len(f) and "." in f[gi]):
                self.no_calls += 1
                if hid:
                    self.hidden["no_calls"] += 1

    def as_dict(self) -> dict[str, int]:
        return {"rows": self.rows, "variant_calls": self.variant_calls,
                "reference_calls": self.reference_calls, "no_calls": self.no_calls}

    def visible(self) -> dict[str, Any]:
        """The counts without the hidden rows, marked so."""
        out = {k: max(0, v - self.hidden[k]) for k, v in self.as_dict().items()}
        out["apoe_excluded"] = True
        return out


def _copy_into(cur, table: str, columns: tuple, lines: list[str]) -> None:
    db_context.bulk_copy(cur, table, columns, StringIO("\n".join(lines) + "\n"))


def report_progress(job_id, msg: str, current: int, log: Log = print) -> None:
    """Write a load's progress line on a connection of its own (HUD-133): a
    commit on the load's connection would commit the half-loaded genome. A
    failed report is logged and never fails the load."""
    from ..database import get_raw_connection, return_raw_connection
    try:
        side = get_raw_connection()
    except Exception as e:  # noqa: BLE001
        log(f"progress report skipped: {e}")
        return
    try:
        side.cursor().execute(
            "UPDATE upload_jobs SET error_message = %s, progress_current = %s WHERE id = %s",
            (msg, current, job_id))
        side.commit()
    except Exception as e:  # noqa: BLE001
        log(f"progress report skipped: {e}")
    finally:
        return_raw_connection(side)


def _pg_load_metrics_snapshot(cur) -> Optional[dict[str, Any]]:
    """Best-effort Postgres storage & WAL snapshot for HUD-426 timing.

    Guarded by a SAVEPOINT so mock cursors, SQLite, or non-PG environments
    never fail or abort the load transaction. Always re-raises tenancy errors."""
    sp_open = False
    try:
        cur.execute("SAVEPOINT load_metrics_snap")
        sp_open = True
        cur.execute("""
            SELECT pg_current_wal_lsn()::text,
                   pg_total_relation_size('variants'),
                   CASE WHEN to_regclass('user_callable_blocks') IS NOT NULL
                        THEN pg_total_relation_size('user_callable_blocks')
                        ELSE 0 END,
                   pg_database_size(current_database()),
                   COALESCE((SELECT n_dead_tup FROM pg_stat_user_tables
                             WHERE relname = 'variants' LIMIT 1), 0)
        """)
        row = cur.fetchone()
        snap = None
        if row and len(row) >= 5 and row[0] is not None:
            snap = {
                "lsn": str(row[0]),
                "variants_bytes": int(row[1]),
                "blocks_bytes": int(row[2]),
                "db_bytes": int(row[3]),
                "dead_tup": int(row[4]),
            }
        cur.execute("RELEASE SAVEPOINT load_metrics_snap")
        sp_open = False
        return snap
    except Exception as exc:  # noqa: BLE001 — optional instrumentation only
        if isinstance(exc, (db_context.NoDbContext, db_context.PrincipalChanged, db_context.PrincipalConflict)):
            raise
        if sp_open:
            try:
                cur.execute("ROLLBACK TO SAVEPOINT load_metrics_snap")
                cur.execute("RELEASE SAVEPOINT load_metrics_snap")
            except Exception:  # noqa: BLE001
                pass
        return None


def _log_load_metrics(raw, cur, before: Optional[dict[str, Any]], *,
                      started: float, visible_rows: int, log: Log) -> None:
    """Log HUD-426 single-transaction WGS load duration, WAL delta, relation
    sizes, dead tuples, and /data free headroom (never includes PII/APOE)."""
    if before is None:
        return
    try:
        after = _pg_load_metrics_snapshot(cur)
        if after is None:
            try:
                raw.rollback()
            except Exception:  # noqa: BLE001
                pass
            return
        cur.execute("SELECT pg_wal_lsn_diff(%s::pg_lsn, %s::pg_lsn)", (after["lsn"], before["lsn"]))
        wrow = cur.fetchone()
        wal_bytes = int(wrow[0]) if (wrow and wrow[0] is not None) else None
        raw.commit()
    except Exception as exc:  # noqa: BLE001 — post-commit metrics must never fail a committed load
        if isinstance(exc, (db_context.NoDbContext, db_context.PrincipalChanged, db_context.PrincipalConflict)):
            raise
        try:
            raw.rollback()
        except Exception:  # noqa: BLE001
            pass
        return

    mb = 1024 * 1024
    gb = 1024 * mb
    duration_s = time.monotonic() - started
    wal_s = f"+{wal_bytes / mb:.1f}MB" if wal_bytes is not None else "n/a"
    free_s = ""
    if os.path.isdir("/data"):
        try:
            st = os.statvfs("/data")
            free_s = f" data_free={(st.f_bavail * st.f_frsize) / gb:.2f}GB"
        except OSError:
            pass
    log(
        f"HUD-426 load metrics: duration={duration_s:.1f}s rows={visible_rows:,} "
        f"wal={wal_s} variants={before['variants_bytes'] / mb:.1f}MB->{after['variants_bytes'] / mb:.1f}MB "
        f"blocks={before['blocks_bytes'] / mb:.1f}MB->{after['blocks_bytes'] / mb:.1f}MB "
        f"db={before['db_bytes'] / mb:.1f}MB->{after['db_bytes'] / mb:.1f}MB "
        f"dead_tup={before['dead_tup']:,}->{after['dead_tup']:,}{free_s}"
    )


def load_genome(raw, user_id, source: GenomeSource, batches: Iterable[list[str]],
                columns: tuple, *, log: Log = print,
                progress: Optional[Callable[[int], None]] = None,
                atomic: bool = True, drop_indexes: bool = True, clear_bundles: bool = True,
                clear_tabix_blocks: bool = True,
                snapshot: Optional[Callable[[Any, str], None]] = None,
                on_loaded: Optional[Callable[[Any, int, int], None]] = None,
                on_committed: Optional[Callable[[], None]] = None,
                before_replace: Optional[Callable[[], None]] = None) -> LoadOutcome:
    """Write one genome under §1's rules. See the module docstring.

    `batches` yields lists of tab-separated COPY lines in `columns` order
    (which must include `user_id`); `source_id` is appended to each line
    here. `snapshot(cur, platform)` runs before the person's genome is
    deleted (the QC concordance sample of it, `platform` "wgs" or "array"
    for the genome being replaced), on this transaction's cursor, so a
    rollback undoes it with everything else (HUD-400); it must not commit. `on_loaded(cur, source_id, rows)` runs inside the
    lock after the copy, before the final commit. `before_replace` runs once
    it is decided the genome will be replaced and before anything is
    deleted — the last point a caller can still refuse.
    """
    user_id = int(user_id)
    cur = raw.cursor()
    locked = False
    indexes_dropped = False
    source_id: Optional[int] = None
    committed_source = False
    def _set_load_timeouts() -> None:
        cur.execute("SET LOCAL statement_timeout = '15min'")
        cur.execute("SET LOCAL idle_in_transaction_session_timeout = '15min'")

    try:
        acquire_import_lock(cur, user_id)
        locked = True
        _set_load_timeouts()
        current = _current_primary(cur, user_id)

        # An array behind whole-genome data: concordance only, no rows.
        if source.kind == "array" and current and current["kind"] in WGS_KINDS:
            cur.execute("CREATE TEMP TABLE IF NOT EXISTS _incoming_calls "
                        "(chrom TEXT, pos INTEGER, ref TEXT, alt TEXT, genotype TEXT) ON COMMIT DROP")
            cur.execute("TRUNCATE _incoming_calls")
            want = ("chrom", "pos", "ref", "alt", "genotype")
            index = [columns.index(c) for c in want]
            for lines in batches:
                picked = []
                for line in lines:
                    f = line.split("\t")
                    picked.append("\t".join(f[i] for i in index))
                if picked:
                    _copy_into(cur, "_incoming_calls", want, picked)
            conc = _concordance_against_variants(cur, "_incoming_calls", user_id)
            conc["against"] = current["kind"]
            source_id = _insert_source(cur, user_id, source)
            cur.execute("UPDATE genome_sources SET concordance = %s WHERE id = %s",
                        (json.dumps(conc), source_id))
            raw.commit()
            log(f"array kept behind the whole genome: concordance {conc['rate']} at {conc['sites']:,} sites; "
                "no variants written")
            return LoadOutcome(source_id=source_id, primary=False, rows=0,
                               replaced_kind=None, concordance=conc)

        if before_replace:
            before_replace()

        load_started = time.monotonic()
        metrics_before = (
            _pg_load_metrics_snapshot(cur)
            if (atomic and source.kind in WGS_KINDS) else None
        )

        # Concordance against what is being replaced, when an array is on
        # either side (WGS against WGS has the QC report's sample).
        # The same file again (re-import) is not compared with itself.
        same_file = bool(current and source.file_sha256 and current.get("file_sha256") == source.file_sha256)
        compare = bool(current) and not same_file and (source.kind == "array" or current["kind"] == "array")
        if compare:
            cur.execute("CREATE TEMP TABLE IF NOT EXISTS _previous_calls "
                        "(chrom TEXT, pos INTEGER, ref TEXT, alt TEXT, genotype TEXT)")
            cur.execute("TRUNCATE _previous_calls")
            cur.execute("INSERT INTO _previous_calls SELECT chrom, pos, ref, alt, genotype "
                        "FROM variants WHERE user_id = %s", (user_id,))
        if snapshot:
            # In the load's transaction (HUD-400): taken on a connection of
            # its own and committed, it outlived a rolled-back load, and QC
            # then compared the genome that stayed with a sample of itself.
            # A savepoint keeps a failed sample from aborting the load.
            platform = "array" if current and current["kind"] == "array" else "wgs"
            cur.execute("SAVEPOINT concordance_sample")
            try:
                snapshot(cur, platform)
                cur.execute("RELEASE SAVEPOINT concordance_sample")
            except Exception as e:  # noqa: BLE001
                cur.execute("ROLLBACK TO SAVEPOINT concordance_sample")
                # What the rollback brings back samples the genome before
                # the one being replaced; QC would compare against the
                # wrong genome. No sample reads as "no previous genome
                # sample on record". If this fails too, the load fails.
                cur.execute("DELETE FROM genome_concordance_sample WHERE user_id = %s", (user_id,))
                log(f"concordance sample skipped: {e}")

        source_id = _insert_source(cur, user_id, source)
        if not atomic:
            raw.commit()
            _set_load_timeouts()
            committed_source = True

        cur.execute("DELETE FROM variants WHERE user_id = %s", (user_id,))
        # Site depth describes the genome being replaced (HUD-321). A
        # bundle's block verdicts always go: a bundle import writes its own
        # in on_loaded, and any other genome must not inherit them. Depth
        # from aligned reads (samtools / mosdepth) goes too unless this is
        # the same file again, since it came from the previous sample's
        # reads.
        if same_file:
            # Block verdicts are the rows with a call_status (m225).
            cur.execute("DELETE FROM user_locus_depth WHERE user_id = %s AND call_status IS NOT NULL",
                        (user_id,))
        else:
            cur.execute("DELETE FROM user_locus_depth WHERE user_id = %s", (user_id,))
        # Callable block ranges always describe the replaced bundle (HUD-507).
        cur.execute("SAVEPOINT clear_callable_blocks")
        try:
            cur.execute("DELETE FROM user_callable_blocks WHERE user_id = %s", (user_id,))
            cur.execute("RELEASE SAVEPOINT clear_callable_blocks")
        except Exception as exc:
            if isinstance(exc, (db_context.NoDbContext, db_context.PrincipalChanged, db_context.PrincipalConflict)):
                raise
            cur.execute("ROLLBACK TO SAVEPOINT clear_callable_blocks")
            cur.execute("RELEASE SAVEPOINT clear_callable_blocks")
            pgcode = getattr(exc, "pgcode", None)
            if pgcode != "42P01" and "no such table" not in str(exc).lower():
                raise
        if clear_bundles:
            cur.execute("DELETE FROM genome_bundles WHERE user_id = %s", (user_id,))
        if not atomic:
            raw.commit()
            _set_load_timeouts()

        if drop_indexes and not atomic and db_context.indexes_may_be_juggled():
            for name, _ in VARIANT_INDEXES:
                cur.execute(f"DROP INDEX IF EXISTS {name}")
            raw.commit()
            _set_load_timeouts()
            indexes_dropped = True

        cols = tuple(columns) + ("source_id",)
        suffix = f"\t{source_id}" if source_id is not None else "\t\\N"
        rows = 0
        tally = CallTally(tuple(columns))
        for lines in batches:
            if not lines:
                continue
            tally.add(lines)
            _copy_into(cur, "variants", cols, [ln + suffix for ln in lines])
            if not atomic:
                raw.commit()
                _set_load_timeouts()
            rows += len(lines)
            if progress:
                progress(rows)

        if indexes_dropped:
            log("Creating indexes...")
            for _, sql in VARIANT_INDEXES:
                cur.execute(sql)
                raw.commit()
                _set_load_timeouts()
            indexes_dropped = False

        conc = None
        if compare:
            conc = _concordance_against_variants(cur, "_previous_calls", user_id)
            conc["against"] = current["kind"]
            cur.execute("DROP TABLE IF EXISTS _previous_calls")

        cur.execute("UPDATE genome_sources SET is_primary = FALSE, superseded_at = now() "
                    "WHERE user_id = %s AND is_primary AND id <> %s", (user_id, source_id))
        # Stored counts leave the hidden positions out, for everyone, and
        # say so (apoe_excluded); a row without the marker predates it.
        calls = tally.visible()
        visible = calls["rows"]
        counts = dict(source.counts)
        counts["stored"] = visible
        counts["apoe_excluded"] = True
        cur.execute("UPDATE genome_sources SET is_primary = TRUE, counts = %s, concordance = %s, "
                    "call_counts = %s WHERE id = %s",
                    (json.dumps(counts), json.dumps(conc) if conc else None,
                     json.dumps(calls), source_id))
        if on_loaded:
            on_loaded(cur, source_id, rows)
        raw.commit()
        # Post-commit only, still inside the per-user advisory lock (HUD-133):
        # a failed/rolled-back load keeps the previous genome's tabix callable
        # blocks intact, and a concurrent import cannot race file install/delete.
        if on_committed:
            on_committed()
        try:
            from . import genome_brief as _gb
            _gb.invalidate_inputs_hash_cache(user_id)
        except Exception:  # noqa: BLE001 — cache invalidation must not fail load
            pass
        try:
            from . import dna_insights_cache as _dic
            _dic.invalidate_dna_insights_cache(user_id)
        except Exception:  # noqa: BLE001 — cache invalidation must not fail load
            pass
        if clear_tabix_blocks:
            try:
                from . import callable_blocks_store as _cbs
                _cbs.delete_tabix_blocks(user_id)
            except Exception as exc:  # noqa: BLE001 — post-commit cleanup must not fail load
                log(f"callable blocks cleanup skipped: {type(exc).__name__}")
        if metrics_before is not None:
            _log_load_metrics(
                raw, cur, metrics_before,
                started=load_started, visible_rows=visible, log=log,
            )
        return LoadOutcome(source_id=source_id, primary=True, rows=rows,
                           replaced_kind=current["kind"] if current else None, concordance=conc,
                           visible_rows=visible)
    except Exception:
        try:
            raw.rollback()
        except Exception:  # noqa: BLE001
            pass
        if committed_source and source_id:
            # Its rows (if any made it in) keep a NULL source_id via the FK.
            try:
                cur.execute("DELETE FROM genome_sources WHERE id = %s AND NOT is_primary", (source_id,))
                raw.commit()
            except Exception:  # noqa: BLE001
                pass
        raise
    finally:
        if indexes_dropped:
            try:
                raw.rollback()
                for _, sql in VARIANT_INDEXES:
                    cur.execute(sql)
                    raw.commit()
            except Exception as e:  # noqa: BLE001
                log(f"Index restore failed: {e}")
        if locked:
            try:
                raw.rollback()
            except Exception:  # noqa: BLE001
                pass
            release_import_lock(cur, user_id)
