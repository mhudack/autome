"""Drive one importer through every case and every universal check.

    from backend.testing.importkit import ImporterSpec, run_suite
    sys.exit(run_suite(SPEC))

Output is one line per (case, check), then a summary line, and the exit code
is non-zero if anything failed — including the importer module failing to
import, which is reported as a failure of every case rather than a crash
that hides them.
"""

from __future__ import annotations

import importlib
import json
import os
import signal
import sys
import tempfile
import time
import traceback
import tracemalloc
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Optional

from . import bootstrap
from .checks import (check_deterministic, check_keys, check_normalized, check_reconcile,
                     check_stored_matches, check_user_swap, guard_fixture_tree, message_problems)
from .diff import canonical_error, canonical_result, check_golden
from .fakedb import FakeConn, FakeDB, Unsupported
from .fuzz import FuzzPolicy, escaped, hostile_inputs
from .owner import Registry, load_registry, load_problems, record_problems

from backend.services.imports import contract as C  # noqa: E402

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)
UNIVERSAL = ("detect", "parse", "deterministic", "reconcile", "owner", "keys", "normalized",
             "golden", "idempotent", "atomic", "malformed", "fuzz")


@dataclass
class ImporterSpec:
    """Everything the kit needs to know about one importer (spec §6.5).

    domain     the fixtures/imports/<domain> directory name
    importer   a dotted module path, or an object with FORMATS/detect/parse/load
    reasons    the importer's closed set of skip-reason codes
    providers  () -> dict, a fresh `ctx.providers` for each run
    key        {table: (value fields)}: what Record.key must be
    units      {"table.column": validator(value) -> problem str | None}
    accepts    containers/extensions the importer takes ("txt", "gz", "zip", "csv")
    counted    (Record) -> bool: which records summary.stored counts (None = all)
    oracle     (case, result_or_exc, ctx) -> [problems]: the domain's own rules
    seed_db    (db, case, ctx, records) -> None: rows already there before a load
    scenario   (case, run) -> [problems]: case["load"]["scenario"] checks
    responder  fakedb responder for SQL the fake can't interpret itself
    patches    [(module path, attribute, value)] applied during load
    volatile   {table: {columns}} ignored when comparing state or outcomes
    fuzz_seed  name of the case whose input seeds the fuzzer
    suite_checks [(name, fn() -> [problems])] run once, importer or not
    fuzz_policy  FuzzPolicy: how this domain's correct importer treats each
               hostile input (None: the HUD-29 genome behavior)
    fuzz_xlsx_seed  name of the case whose .xlsx input seeds the workbook fuzz
    raw_text   stored free text keeps formula-looking and markup text as
               written (a food name is the person's text; it is escaped on
               output, N-T2/N-T5), so `normalized` doesn't flag it
    """
    domain: str
    importer: Any
    reasons: frozenset
    cases: Optional[Path] = None
    providers: Callable[[], dict] = dict
    key: dict = field(default_factory=dict)
    units: dict = field(default_factory=dict)
    accepts: tuple = ("txt",)
    counted: Optional[Callable] = None
    oracle: Optional[Callable] = None
    seed_db: Optional[Callable] = None
    scenario: Optional[Callable] = None
    responder: Optional[Callable] = None
    patches: list = field(default_factory=list)
    volatile: dict = field(default_factory=dict)
    fuzz_seed: Optional[str] = None
    suite_checks: list = field(default_factory=list)
    fuzz_policy: Optional[FuzzPolicy] = None
    fuzz_xlsx_seed: Optional[str] = None
    raw_text: bool = False
    registry: Optional[Registry] = None
    user_id: int = 4242
    other_user_id: int = 4343
    bystander_id: int = 9999
    timeout: int = 120
    fuzz: bool = True
    guard: bool = True


class Report:
    def __init__(self, out=sys.stdout):
        self.results: list[tuple] = []
        self.out = out

    def add(self, case, check, problems, note=""):
        problems = [p for p in (problems or []) if p]
        self.results.append((case, check, not problems, problems))
        mark = "ok  " if not problems else "FAIL"
        line = f"  {mark} {case:<34} {check:<14}"
        if problems:
            line += " " + problems[0]
        elif note:
            line += " " + note
        print(line, file=self.out)
        for p in problems[1:6]:
            print(f"       {'':<34} {'':<14} {p}", file=self.out)

    @property
    def failed(self):
        return [r for r in self.results if not r[2]]

    def failed_checks(self) -> set:
        return {r[1] for r in self.failed}


class Timeout(Exception):
    pass


@contextmanager
def time_limit(seconds):
    if seconds and hasattr(signal, "SIGALRM"):
        def handler(*_):
            raise Timeout(f"took longer than {seconds}s")
        old = signal.signal(signal.SIGALRM, handler)
        signal.alarm(seconds)
        try:
            yield
        finally:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, old)
    else:
        yield


def _resolve(importer):
    if isinstance(importer, str):
        return importlib.import_module(importer)
    return importer


def _head(path: Path) -> bytes:
    with open(path, "rb") as f:
        return f.read(65536)


def _ctx(spec, case, user_id=None, **kw):
    """A case may set the person's zone (`"tz"`) and the import options
    (`"options"`, e.g. per-day conflict choices)."""
    opts = dict(case.get("options") or {})
    opts.update(kw.get("options", {}))
    return C.ImportContext(user_id=user_id or spec.user_id, filename=case.get("filename", "upload.txt"),
                           now=NOW, tz=case.get("tz", "UTC"), providers=spec.providers(),
                           options=opts)


def _desc(exc) -> str:
    tb = traceback.extract_tb(exc.__traceback__)
    where = f" at {Path(tb[-1].filename).name}:{tb[-1].lineno}" if tb else ""
    return f"{type(exc).__name__}: {str(exc)[:200]}{where}"


def _is_import_error(exc) -> bool:
    return isinstance(exc, C.ImportError)


def _line_count(path: Path) -> Optional[int]:
    """Lines in a text input; None for an archive or workbook, whose
    source_line counts rows inside it rather than lines of the file."""
    if path.suffix in (".gz", ".zip", ".xlsx"):
        return None
    with open(path, "rb") as f:
        magic = f.read(4)
        if magic == b"PK\x03\x04" or magic[:2] == b"\x1f\x8b":
            return None
        f.seek(0)
    with open(path, "rb") as f:
        return sum(1 for _ in f)


def _strip_volatile(rows_by_table: dict, volatile: dict, user_id) -> dict:
    from .fakedb import norm
    out = {}
    for t, rows in rows_by_table.items():
        drop = set(volatile.get(t, ())) | {"id"}
        mine = [tuple(sorted((k, norm(v) or "") for k, v in r.items() if k not in drop))
                for r in rows if norm(r.get("user_id")) in (norm(user_id), None)]
        out[t] = sorted(mine)
    return out


@contextmanager
def patched(patches, module):
    saved = []
    try:
        for mod_name, attr, value in patches:
            try:
                mod = importlib.import_module(mod_name)
            except Exception:  # noqa: BLE001
                continue
            if hasattr(mod, attr):
                saved.append((mod, attr, getattr(mod, attr)))
                setattr(mod, attr, value)
            # Also wherever the importer imported it by name.
            for name, m in list(sys.modules.items()):
                pkg = getattr(module, "__name__", None)
                if pkg and name.startswith(pkg) and m is not None and getattr(m, attr, None) is not None \
                        and m is not mod:
                    saved.append((m, attr, getattr(m, attr)))
                    setattr(m, attr, value)
        yield
    finally:
        for mod, attr, value in reversed(saved):
            setattr(mod, attr, value)


class Suite:
    def __init__(self, spec: ImporterSpec, report: Report):
        self.spec, self.r = spec, report
        self.mod = None
        self.mod_error = None
        try:
            self.mod = _resolve(spec.importer)
            missing = [n for n in ("FORMATS", "detect", "parse", "load") if not hasattr(self.mod, n)]
            if missing:
                self.mod_error = f"importer has no {', '.join(missing)}"
        except Exception as e:  # noqa: BLE001 — reported, not raised
            self.mod_error = f"importer not yet available: {_desc(e)}"
        self.registry = spec.registry or load_registry()
        self.cases_dir = spec.cases or (bootstrap.ROOT / "fixtures" / "imports" / spec.domain)

    # -- runs ----------------------------------------------------------------
    def parse(self, path, ctx):
        with time_limit(self.spec.timeout):
            return self.mod.parse(Path(path), ctx)

    def outcome(self, case, path, user_id=None):
        try:
            res = self.parse(path, _ctx(self.spec, case, user_id))
            return res, None
        except Exception as e:  # noqa: BLE001
            return None, e

    def load(self, db, result, ctx):
        conn = FakeConn(db)
        bootstrap.guard_database()
        with patched(self.spec.patches, self.mod), time_limit(self.spec.timeout):
            return self.mod.load(conn, result, ctx)

    def new_db(self, case, ctx, result):
        db = FakeDB(responder=self.spec.responder)
        # Someone else's rows in every table this import writes, to see
        # whether the load touches them.
        tables = sorted({r.table for r in result.records})
        for t in tables:
            if self.registry.kind(t) == "owned":
                proto = next(r for r in result.records if r.table == t)
                row = dict(proto.values)
                row["user_id"] = self.spec.bystander_id
                db.seed(t, [row])
        if self.spec.seed_db:
            self.spec.seed_db(db, case, ctx, result.records)
        return db

    # -- the suite -------------------------------------------------------------
    def run(self) -> int:
        spec = self.spec
        print(f"importkit: {spec.domain} ({spec.importer if isinstance(spec.importer, str) else 'object'})",
              file=self.r.out)
        if spec.guard:
            self.r.add("<fixtures>", "guard", guard_fixture_tree(self.cases_dir))
        for name, fn in spec.suite_checks:
            try:
                problems = fn()
            except Exception as e:  # noqa: BLE001
                problems = [_desc(e)]
            self.r.add("<suite>", name, problems)
        cases = sorted(p.parent for p in self.cases_dir.glob("*/case.json"))
        if not cases:
            self.r.add("<suite>", "cases", [f"no cases under {self.cases_dir}"])
        if self.mod_error:
            for c in cases:
                self.r.add(c.name, "importer", [self.mod_error])
            return self.finish()
        self.outcomes = {}
        for cdir in cases:
            case = json.loads((cdir / "case.json").read_text())
            case["_dir"] = cdir
            try:
                self.run_case(cdir.name, case)
            except Exception as e:  # noqa: BLE001 — the kit itself broke; say so
                self.r.add(cdir.name, "kit", [f"kit error: {_desc(e)}"])
        for cdir in cases:
            case = json.loads((cdir / "case.json").read_text())
            other = (case.get("oracle") or {}).get("same_outcome_as")
            if other:
                self.r.add(cdir.name, "same_outcome", self.same_outcome(cdir.name, other))
        if spec.fuzz:
            self.run_fuzz()
        return self.finish()

    def finish(self) -> int:
        failed = self.r.failed
        passed = len(self.r.results) - len(failed)
        print(f"{passed} passed, {len(failed)} failed", file=self.r.out)
        return 1 if failed else 0

    def run_case(self, name, case):
        spec = self.spec
        path = case["_dir"] / case.get("input", "input.txt")
        expect = case.get("expect", {"outcome": "ok"})
        # detect
        det = case.get("detect", "skip")
        if det != "skip":
            try:
                got = self.mod.detect(path, _head(path))
                problems = []
                if det is None and got is not None:
                    problems.append(f"detect returned {got!r} for a file that isn't this format")
                elif isinstance(det, dict) and det.get("contains"):
                    # "contains" is one substring or a list of acceptable ones.
                    want = det["contains"] if isinstance(det["contains"], list) else [det["contains"]]
                    if not isinstance(got, str) or not any(w in got.lower() for w in want):
                        problems.append(f"detect returned {got!r}, expected a format containing "
                                        f"{' or '.join(map(repr, want))}")
                    elif got not in tuple(self.mod.FORMATS):
                        problems.append(f"detect returned {got!r}, which is not in FORMATS")
                elif isinstance(det, dict) and det.get("any"):
                    if got is not None and not isinstance(got, str):
                        problems.append(f"detect returned {type(got).__name__}")
            except Exception as e:  # noqa: BLE001
                problems = [f"detect raised {_desc(e)}"]
            self.r.add(name, "detect", problems)

        ctx = _ctx(spec, case)
        result, exc = self.outcome(case, path)
        self.outcomes[name] = (result, exc)
        kind = expect.get("outcome", "ok")

        if kind == "error":
            want = expect.get("error")
            problems = []
            if exc is None:
                problems.append(f"parsed {result.summary.parsed} rows; expected {want}")
            elif not _is_import_error(exc):
                problems.append(f"bare exception {_desc(exc)}; expected {want}")
            else:
                names = [k.__name__ for k in type(exc).__mro__]
                if want and want not in names:
                    problems.append(f"raised {type(exc).__name__} ({exc}); expected {want}")
                problems += message_problems(exc, path)
            self.r.add(name, "malformed", problems)
            if exc is not None and _is_import_error(exc):
                self.r.add(name, "golden", check_golden(case["_dir"] / "expected.json", canonical_error(exc)))
            if spec.oracle and case.get("oracle"):
                self.r.add(name, "oracle", spec.oracle(case, exc if exc else result, ctx))
            return

        if exc is not None:
            if kind == "any" and _is_import_error(exc):
                self.r.add(name, "parse", message_problems(exc, path), note=f"refused: {type(exc).__name__}")
                if spec.oracle and case.get("oracle"):
                    self.r.add(name, "oracle", spec.oracle(case, exc, ctx))
                return
            self.r.add(name, "parse", [f"raised {_desc(exc)}" if not _is_import_error(exc)
                                       else f"refused a valid file: {type(exc).__name__}: {exc}"])
            return
        self.r.add(name, "parse", [], note=f"{result.summary.parsed} rows, {len(result.records)} records")
        canon = canonical_result(result)

        again, exc2 = self.outcome(case, path)
        self.r.add(name, "deterministic",
                   [f"second parse raised {_desc(exc2)}"] if exc2 else
                   check_deterministic(canon, canonical_result(again)))
        self.r.add(name, "reconcile", check_reconcile(result, spec.reasons)
                   + check_stored_matches(result, spec.counted))
        other, exc3 = self.outcome(case, path, user_id=spec.other_user_id)
        owner = record_problems(result.records, spec.user_id, self.registry)
        if exc3:
            owner.append(f"parse for another user raised {_desc(exc3)}")
        else:
            owner += check_user_swap(result, other, spec.user_id, spec.other_user_id)
        self.r.add(name, "owner", owner)
        self.r.add(name, "keys", check_keys(result, spec.key, _line_count(path)))
        self.r.add(name, "normalized", check_normalized(result, spec.units, raw_text=spec.raw_text))
        if spec.oracle and case.get("oracle"):
            try:
                self.r.add(name, "oracle", spec.oracle(case, result, ctx))
            except Exception as e:  # noqa: BLE001
                self.r.add(name, "oracle", [f"oracle raised {_desc(e)}"])
        self.r.add(name, "golden", check_golden(case["_dir"] / "expected.json", canon))
        if case.get("load", True) is not False:
            self.run_load(name, case, path, result)

    def run_load(self, name, case, path, result):
        spec = self.spec
        ctx = _ctx(spec, case)
        # owner + summary
        db = self.new_db(case, ctx, result)
        before = db.snapshot()
        try:
            summary = self.load(db, result, ctx)
            problems = load_problems(db, before, spec.user_id, self.registry)
            if not isinstance(summary, C.ImportSummary):
                problems.append(f"load returned {type(summary).__name__}, not ImportSummary")
            elif not summary.reconciles():
                problems.append(f"load summary does not reconcile: parsed {summary.parsed}, "
                                f"stored {summary.stored}, skipped {sum(summary.skipped.values())}")
            if db.working != db.committed and _strip_volatile(
                    {k: v.rows for k, v in db.working.items() if not v.temp}, {}, spec.user_id) != \
                    _strip_volatile({k: v.rows for k, v in db.committed.items() if not v.temp}, {},
                                    spec.user_id):
                problems.append("load returned with uncommitted writes")
            self.r.add(name, "load_owner", problems)
        except Exception as e:  # noqa: BLE001
            self.r.add(name, "load_owner", [f"load raised {_desc(e)}"])
            return
        scenario = (case.get("load") or {}).get("scenario") if isinstance(case.get("load"), dict) else None
        # idempotent
        if not scenario:
            db2 = self.new_db(case, ctx, result)
            try:
                self.load(db2, result, ctx)
                first = _strip_volatile(db2.snapshot(), spec.volatile, spec.user_id)
                again, _ = self.outcome(case, path)
                try:
                    self.load(db2, again, _ctx(spec, case))
                    second = _strip_volatile(db2.snapshot(), spec.volatile, spec.user_id)
                    diff = [t for t in sorted(set(first) | set(second)) if first.get(t) != second.get(t)]
                    self.r.add(name, "idempotent",
                               [f"importing the same file twice changed {', '.join(diff)} "
                                f"({sum(len(second.get(t, [])) for t in diff)} rows after, "
                                f"{sum(len(first.get(t, [])) for t in diff)} before)"] if diff else [])
                except C.WouldOverwrite:
                    self.r.add(name, "idempotent", [], note="refused the re-import (WouldOverwrite)")
            except Exception as e:  # noqa: BLE001
                self.r.add(name, "idempotent", [f"load raised {_desc(e)}"])
            # atomic: fail a write half-way through; nothing may be left behind.
            probe = self.new_db(case, ctx, result)
            try:
                self.load(probe, result, ctx)
                n = probe._write_n
            except Exception:  # noqa: BLE001
                n = 0
            if n >= 2:
                db3 = self.new_db(case, ctx, result)
                pre = _strip_volatile(db3.snapshot(), {}, spec.user_id)
                db3.fail_at_write = max(2, n // 2)
                try:
                    self.load(db3, result, ctx)
                    self.r.add(name, "atomic", ["a database error mid-load was swallowed: load returned "
                                                "normally after write %d of %d failed" % (max(2, n // 2), n)])
                except Exception:  # noqa: BLE001 — expected
                    post = _strip_volatile(db3.snapshot(), {}, spec.user_id)
                    diff = [t for t in sorted(set(pre) | set(post)) if pre.get(t) != post.get(t)]
                    self.r.add(name, "atomic", [f"a failure at write {max(2, n // 2)} of {n} left "
                                                f"committed changes in {', '.join(diff)}"] if diff else [])
            else:
                self.r.add(name, "atomic", [], note=f"{n} write(s): nothing to interrupt")
        if scenario and spec.scenario:
            run = SimpleNamespace(suite=self, case=case, path=path, result=result, ctx=ctx,
                                  new_db=lambda: FakeDB(responder=spec.responder),
                                  load=self.load, parse=lambda uid=None: self.outcome(case, path, uid),
                                  ctx_for=lambda uid: _ctx(spec, case, uid))
            try:
                self.r.add(name, f"scenario", spec.scenario(case, run))
            except Exception as e:  # noqa: BLE001
                self.r.add(name, "scenario", [f"scenario raised {_desc(e)}"])

    def same_outcome(self, name, other):
        a, b = self.outcomes.get(name), self.outcomes.get(other)
        if not a or not b:
            return [f"no outcome for {other}"]
        (ra, ea), (rb, eb) = a, b
        if ea or eb:
            if type(ea) is not type(eb):
                return [f"{name}: {type(ea).__name__ if ea else 'parsed'}; {other}: "
                        f"{type(eb).__name__ if eb else 'parsed'}"]
            return []
        drop = {c for cols in self.spec.volatile.values() for c in cols}

        def view(res):
            c = canonical_result(res)
            for r in c["records"]:
                for k in list(r["values"]):
                    if k in drop:
                        r["values"].pop(k)
                r.pop("source_line")
            c["summary"].pop("detected", None)
            return c
        va, vb = view(ra), view(rb)
        if va != vb:
            from .diff import compare
            return [f"differs from {other}: " + "; ".join(compare(va, vb, limit=3))]
        return []

    def run_fuzz(self):
        spec = self.spec
        seed_case = spec.fuzz_seed
        if not seed_case:
            self.r.add("<fuzz>", "fuzz", ["no fuzz_seed case named in the spec"])
            return
        case = json.loads((self.cases_dir / seed_case / "case.json").read_text())
        seed = (self.cases_dir / seed_case / case.get("input", "input.txt")).read_bytes()
        ext = "." + spec.accepts[0] if spec.accepts else ".txt"
        xseed = None
        if spec.fuzz_xlsx_seed:
            xcase = json.loads((self.cases_dir / spec.fuzz_xlsx_seed / "case.json").read_text())
            xseed = (self.cases_dir / spec.fuzz_xlsx_seed / xcase.get("input", "input.xlsx")).read_bytes()
        with tempfile.TemporaryDirectory(prefix="importkit_fuzz_") as tmp:
            work = Path(tmp) / "inputs"
            for h in hostile_inputs(seed, work, ext, spec.fuzz_policy, xseed):
                problems = []
                try:
                    got = self.mod.detect(h.path, _head(h.path))
                    if got is not None and not isinstance(got, str):
                        problems.append(f"detect returned {type(got).__name__}")
                except Exception as e:  # noqa: BLE001
                    problems.append(f"detect raised {_desc(e)}")
                ctx = C.ImportContext(user_id=spec.user_id, filename=h.filename, now=NOW,
                                      providers=spec.providers())
                cwd = os.getcwd()
                os.chdir(tmp)
                if h.memory_ceiling:
                    tracemalloc.start()
                t0 = time.monotonic()
                try:
                    res = self.parse(h.path, ctx)
                    exc = None
                except Exception as e:  # noqa: BLE001
                    res, exc = None, e
                finally:
                    peak = tracemalloc.get_traced_memory()[1] if h.memory_ceiling else 0
                    if h.memory_ceiling:
                        tracemalloc.stop()
                    os.chdir(cwd)
                took = time.monotonic() - t0
                if exc is not None and not _is_import_error(exc):
                    problems.append(f"bare exception {_desc(exc)}")
                elif exc is None:
                    if h.want in ("refuse", "too_large"):
                        problems.append(f"accepted: {res.summary.parsed} rows, {len(res.records)} records")
                    else:
                        problems += check_reconcile(res, spec.reasons)
                        problems += check_normalized(res, spec.units, raw_text=spec.raw_text)
                if exc is not None and _is_import_error(exc):
                    problems += message_problems(exc, h.path) if h.path.stat().st_size < (8 << 20) else []
                    code = getattr(exc, "code", None)
                    if h.codes and code not in h.codes:
                        problems.append(f"refused with code {code!r}; expected one of {list(h.codes)}")
                if h.memory_ceiling and peak > h.memory_ceiling:
                    problems.append(f"peak memory {peak / (1 << 20):.0f} MB while refusing "
                                    f"(ceiling {h.memory_ceiling >> 20} MB): not streaming")
                problems += [f"wrote {p} outside the upload" for p in escaped(h, [tmp, work, Path(tmp).parent])]
                note = f"{type(exc).__name__ if exc else 'parsed'} in {took:.1f}s"
                self.r.add(f"<fuzz> {h.name}", "fuzz", problems, note=note)


def run_suite(spec: ImporterSpec, report: Optional[Report] = None) -> int:
    report = report or Report()
    return Suite(spec, report).run()
