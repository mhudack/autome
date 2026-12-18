#!/usr/bin/env python3
"""The import kit's own test: a check that cannot fail is not a check.

A small, correct toy importer (weights from a CSV) must pass every universal
check. Then, for each check, a copy of the toy with one deliberate defect
must fail *that* check. Also: the fixture guard catches a planted genome, a
real-looking header and a family name; every fixtures/imports/<domain> has
its test_import_<domain>.py; goldens refuse to update under CI; the network
is blocked; the fake database refuses SQL it can't interpret.

    .venv/bin/python backend/testing/importkit/test_importkit.py
"""

from __future__ import annotations

import io
import json
import os
import socket
import sys
import tempfile
import zipfile
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from backend.testing.importkit import ImporterSpec, Report, run_suite  # noqa: E402
from backend.testing.importkit import bootstrap, checks, diff  # noqa: E402
from backend.testing.importkit.fakedb import FakeConn, FakeDB, Unsupported  # noqa: E402
from backend.testing.importkit.owner import Registry  # noqa: E402
from backend.services.imports.contract import (ImportSummary, MalformedInput, ParseResult,  # noqa: E402
                                               Record, TooLarge, UnsupportedFormat)

HEADER = "# SYNTHETIC FIXTURE toy weights for the importkit meta-test"
REASONS = frozenset({"invalid_row", "duplicate"})
REGISTRY = Registry(frozenset({"toy_weights"}), {})


# ------------------------------------------------------------ the toy --

class Toy:
    """A correct importer for `date,kg` CSVs. Subclasses each break one rule."""
    FORMATS = ("toy_csv",)

    def detect(self, path, head):
        return "toy_csv" if head.startswith(HEADER.encode()) else None

    def read_text(self, path):
        path = Path(path)
        if path.stat().st_size > 1 << 20:
            raise TooLarge("The file is larger than 1 MB.")
        raw = path.read_bytes()
        if raw[:2] == b"\x1f\x8b" or raw[:2] == b"PK":
            raise UnsupportedFormat("Archives are not accepted.")
        if b"\x00" in raw:
            raise MalformedInput("The file contains NUL bytes.")
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            raise MalformedInput("The file is not UTF-8.") from None
        return text.lstrip("﻿")

    def rows(self, text):
        lines = text.split("\n")
        if not lines or lines[0].rstrip("\r") != HEADER or len(lines) < 2 or lines[1].strip() != "date,kg":
            raise UnsupportedFormat("This is not a toy weights file.")
        for n, line in enumerate(lines[2:], start=3):
            line = line.rstrip("\r")
            if line:
                yield n, line

    def parse_row(self, line):
        d, _, kg = line.partition(",")
        datetime.strptime(d, "%Y-%m-%d")
        w = float(kg)
        if not 20 <= w <= 300:
            raise ValueError
        return d, w

    def record(self, ctx, n, d, w):
        y, m, dd = (int(x) for x in d.split("-"))
        return Record("toy_weights", (d,), {"user_id": ctx.user_id, "date": d, "kg": w,
                                           "measured_at": datetime(y, m, dd, 7, tzinfo=timezone.utc)}, n)

    def parse(self, path, ctx):
        text = self.read_text(path)
        s = ImportSummary(detected={"format": "toy_csv"})
        out, seen = [], set()
        for n, line in self.rows(text):
            s.parsed += 1
            try:
                d, w = self.parse_row(line)
            except ValueError:
                s.skip("invalid_row")
                continue
            if d in seen:
                s.skip("duplicate")
                continue
            seen.add(d)
            out.append(self.record(ctx, n, d, w))
        s.stored = len(out)
        if not out:
            raise MalformedInput(f"No usable rows ({s.parsed} read).")
        return ParseResult(out, s)

    def delete_sql(self):
        return "DELETE FROM toy_weights WHERE user_id = %s", True

    def load(self, conn, result, ctx):
        cur = conn.cursor()
        try:
            sql, bind = self.delete_sql()
            cur.execute(sql, (ctx.user_id,) if bind else None)
            for r in result.records:
                v = r.values
                cur.execute("INSERT INTO toy_weights (user_id, date, kg, measured_at) VALUES (%s, %s, %s, %s)",
                            (v["user_id"], v["date"], v["kg"], v["measured_at"]))
                self.after_row(conn)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        s = result.summary
        return ImportSummary(s.parsed, s.stored, dict(s.skipped), list(s.warnings), dict(s.detected))

    def after_row(self, conn):
        pass


class BadDetect(Toy):
    def detect(self, path, head):
        return None


class BadParse(Toy):
    def parse(self, path, ctx):
        raise KeyError("kg")


class BadDeterministic(Toy):
    n = 0

    def record(self, ctx, n, d, w):
        BadDeterministic.n += 1
        r = super().record(ctx, n, d, w)
        r.values["kg"] = w + BadDeterministic.n * 1e-9
        return r


class BadReconcile(Toy):
    def parse(self, path, ctx):
        res = super().parse(path, ctx)
        res.summary.skipped.pop("invalid_row", None)
        return res


class BadOwner(Toy):
    def record(self, ctx, n, d, w):
        return replace(super().record(ctx, n, d, w)) if False else Record(
            "toy_weights", (d,), {**super().record(ctx, n, d, w).values, "user_id": 1}, n)


class BadKeys(Toy):
    def record(self, ctx, n, d, w):
        r = super().record(ctx, n, d, w)
        return Record(r.table, (d[:7],), r.values, r.source_line)


class BadNormalized(Toy):
    def record(self, ctx, n, d, w):
        r = super().record(ctx, n, d, w)
        r.values["measured_at"] = r.values["measured_at"].replace(tzinfo=None)
        return r


class BadGolden(Toy):
    def parse_row(self, line):
        d, w = super().parse_row(line)
        return d, round(w)


class BadIdempotent(Toy):
    def delete_sql(self):
        return "SELECT 1", False


class BadAtomic(Toy):
    def after_row(self, conn):
        conn.commit()


class BadLoadOwner(Toy):
    def delete_sql(self):
        return "DELETE FROM toy_weights", False


class BadMalformed(Toy):
    def rows(self, text):
        if not text.startswith(HEADER):
            raise ValueError("bad header: " + text.split("\n")[0])
        yield from super().rows(text)


class BadFuzz(Toy):
    def read_text(self, path):
        return Path(path).read_bytes().decode("utf-8")   # no size cap, no strictness


BROKEN = {
    "detect": BadDetect, "parse": BadParse, "deterministic": BadDeterministic,
    "reconcile": BadReconcile, "owner": BadOwner, "keys": BadKeys, "normalized": BadNormalized,
    "golden": BadGolden, "idempotent": BadIdempotent, "atomic": BadAtomic,
    "load_owner": BadLoadOwner, "malformed": BadMalformed, "fuzz": BadFuzz,
}


# ------------------------------------------------------------ fixtures --

def make_cases(root: Path) -> Path:
    d = root / "toy"
    rows_ok = [f"2026-01-{i:02d},{70 + i * 0.1:.1f}" for i in range(1, 21)]
    cases = {
        "basic": ("\n".join([HEADER, "date,kg"] + rows_ok) + "\n", {"outcome": "ok"}, {"contains": "toy"}),
        "messy": ("\n".join([HEADER, "date,kg"] + rows_ok[:5] + ["2026-01-02,71.0", "nonsense,1",
                                                                 "2026-02-30,70"]) + "\n",
                  {"outcome": "ok"}, {"contains": "toy"}),
        "bad_header": ("# SYNTHETIC FIXTURE\nweight,when\n71,2026-01-01\n",
                       {"outcome": "error", "error": "UnsupportedFormat"}, None),
    }
    for name, (text, expect, det) in cases.items():
        c = d / name
        c.mkdir(parents=True)
        (c / "input.csv").write_text(text)
        (c / "case.json").write_text(json.dumps({
            "provenance": {"kind": "synthetic", "generator": "test_importkit.py"},
            "input": "input.csv", "filename": "weights.csv", "detect": det, "expect": expect}))
    good = Toy()
    from backend.services.imports.contract import ImportContext
    for name in cases:
        c = d / name
        ctx = ImportContext(user_id=4242, filename="weights.csv", now=datetime(2026, 1, 1, tzinfo=timezone.utc))
        try:
            canon = diff.canonical_result(good.parse(c / "input.csv", ctx))
        except Exception as e:  # noqa: BLE001
            canon = diff.canonical_error(e)
        (c / "expected.json").write_text(diff.golden_text(canon))
    return d


def spec_for(importer, cases: Path, fuzz: bool) -> ImporterSpec:
    return ImporterSpec(domain="toy", importer=SimpleNamespace(
        FORMATS=importer.FORMATS, detect=importer.detect, parse=importer.parse, load=importer.load),
        reasons=REASONS, cases=cases, accepts=("csv",), registry=REGISTRY, fuzz_seed="basic",
        fuzz=fuzz, key={"toy_weights": ("date",)},
        units={"toy_weights.kg": lambda v: None if isinstance(v, float) and 20 <= v <= 300 else "kg 20–300"})


def run(importer, cases, fuzz=False):
    rep = Report(out=io.StringIO())
    code = run_suite(spec_for(importer, cases, fuzz), rep)
    return code, rep


# ----------------------------------------------------------------- tests --

def test_good_toy_passes_everything(cases):
    code, rep = run(Toy(), cases, fuzz=True)
    failed = [f"{c}/{k}: {p[0]}" for c, k, ok, p in rep.results if not ok]
    assert code == 0 and not failed, "the correct toy failed:\n  " + "\n  ".join(failed)
    ran = {r[1] for r in rep.results}
    missing = {"detect", "parse", "deterministic", "reconcile", "owner", "keys", "normalized", "golden",
               "idempotent", "atomic", "load_owner", "malformed", "fuzz", "guard"} - ran
    assert not missing, f"checks that never ran on the good toy: {missing}"


def test_each_broken_toy_fails_its_check(cases):
    problems = []
    for check, cls in BROKEN.items():
        code, rep = run(cls(), cases, fuzz=(check == "fuzz"))
        if code == 0 or check not in rep.failed_checks():
            problems.append(f"{cls.__name__}: expected `{check}` to fail; failed: {sorted(rep.failed_checks())}")
    assert not problems, "\n  ".join(problems)


def test_missing_importer_is_a_failure(cases):
    code, rep = run_missing(cases)
    assert code == 1
    assert any("not yet available" in p[0] for _, k, ok, p in rep.results if not ok and k == "importer")


def run_missing(cases):
    rep = Report(out=io.StringIO())
    spec = replace(spec_for(Toy(), cases, False), importer="backend.services.imports.no_such_importer")
    return run_suite(spec, rep), rep


def test_guard_catches_planted_data():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "d" / "real").mkdir(parents=True)
        (root / "d" / "real" / "case.json").write_text(json.dumps({"provenance": {"kind": "synthetic"}}))
        rows = "".join(f"rs{i}\t1\t{1000 + i}\tAG\n" for i in range(6000))
        (root / "d" / "real" / "input.txt").write_text(
            "# This data file generated by 23andMe at: Mon Jan 01 2024\n" + rows)
        (root / "d" / "named").mkdir()
        (root / "d" / "named" / "case.json").write_text(json.dumps({"provenance": {"kind": "synthetic"}}))
        (root / "d" / "named" / "input.txt").write_text(f"{HEADER}\nemail,person@gmail.com\n")
        (root / "d" / "vend").mkdir()
        (root / "d" / "vend" / "case.json").write_text(json.dumps({"provenance": {"kind": "vendored"}}))
        (root / "d" / "vend" / "input.txt").write_text("x\n")
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("g.txt", rows)
        (root / "d" / "stray.zip").write_bytes(buf.getvalue())
        found = "\n".join(checks.guard_fixture_tree(root))
        for needle in ("genome-sized", "without the 'SYNTHETIC FIXTURE' marker", "deny-listed",
                       "vendored input needs source and license", "stray.zip"):
            assert needle in found, f"guard missed {needle!r}:\n{found}"


def test_real_fixture_tree_is_clean_and_every_domain_has_a_test():
    imports = bootstrap.ROOT / "fixtures" / "imports"
    assert imports.is_dir(), imports
    problems = checks.guard_fixture_tree(bootstrap.ROOT / "fixtures") + checks.check_domains_have_tests(imports)
    assert not problems, "\n  ".join(problems)


def test_golden_update_refused_under_ci():
    old = dict(os.environ)
    try:
        os.environ["IMPORTKIT_UPDATE"] = "1"
        os.environ["CI"] = "true"
        try:
            diff.check_golden(Path(tempfile.gettempdir()) / "never_written.json", {"records": [], "summary": {}})
            raise AssertionError("IMPORTKIT_UPDATE=1 was honored under CI")
        except diff.GoldenRefused:
            pass
    finally:
        os.environ.clear()
        os.environ.update(old)


def test_network_is_blocked():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.connect(("93.184.216.34", 80))
        raise AssertionError("a test reached the network")
    except bootstrap.NetworkBlocked:
        pass
    finally:
        s.close()


def test_fakedb_refuses_what_it_cannot_interpret():
    db = FakeDB()
    cur = FakeConn(db).cursor()
    for sql in ("SELECT a FROM t WHERE a = 1 OR b = 2", "SELECT * FROM a JOIN b ON a.id = b.id",
                "WITH x AS (SELECT 1) SELECT * FROM x"):
        try:
            cur.execute(sql)
            raise AssertionError(f"fakedb accepted {sql!r}")
        except Unsupported:
            pass
    cur.execute("INSERT INTO t (user_id, v) VALUES (%s, %s)", (1, "a"))
    db.rollback()
    assert db.rows("t", committed=False) == [], "rollback kept an uncommitted insert"


def test_guard_wants_the_marker_on_every_synthetic_input():
    """HUD-27: a food CSV has no genotype rows, so the marker rule can't
    hang on them; and a workbook's marker lives in a text cell."""
    from backend.testing.importkit import synth
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        def case(name, fname, data):
            (root / name).mkdir()
            (root / name / "case.json").write_text(json.dumps({"provenance": {"kind": "synthetic"},
                                                               "input": fname}))
            (root / name / fname).write_bytes(data)
        case("csv_bare", "input.csv", b"Date,Meal,Calories\n2025-03-01,Lunch,500\n")
        case("xlsx_bare", "input.xlsx", synth.xlsx_bytes([("Food Log", [["Date", "Food Name"], [45717, "Oats"]])]))
        case("xlsx_marked", "input.xlsx",
             synth.xlsx_bytes([("Food Log", [["Date", "Food Name"], [45717, "SYNTHETIC FIXTURE oats"]])]))
        case("utf16_marked", "input.csv", "Day,Food Name\n2025-03-01,SYNTHETIC FIXTURE oats\n".encode("utf-16"))
        found = checks.guard_fixture_tree(root)
        flagged = {p.split("/")[0] for p in found}
        assert flagged == {"csv_bare", "xlsx_bare"}, found


def test_normalized_text_rules():
    from backend.services.imports.contract import Record
    def res(name):
        return ParseResult([Record("t", ("k",), {"name": name}, 1)], ImportSummary(1, 1))
    assert checks.check_normalized(res("Oat\u200bmeal"), {}), "zero-width character not flagged"
    assert checks.check_normalized(res("Tea \u202eexe"), {}), "bidi override not flagged"
    assert checks.check_normalized(res("Bell\x07pepper"), {}), "C0 control not flagged"
    assert checks.check_normalized(res("=SUM(A1)"), {}), "formula not flagged by default"
    assert not checks.check_normalized(res("=SUM(A1)"), {}, raw_text=True), "raw_text still flags a formula"
    assert not checks.check_normalized(res("<script>x</script>"), {}, raw_text=True)


def test_xlsx_writer_is_reproducible_and_fuzz_policy_applies():
    from backend.testing.importkit import synth
    from backend.testing.importkit.fuzz import FuzzPolicy, hostile_inputs
    sheets = [("Food Log", [["Date", "Time", "Food Name", "Calories (kcal)"],
                            [synth.XDate(45717), synth.XTime(0.35), "SYNTHETIC FIXTURE oats", 150.5]])]
    a, b = synth.xlsx_bytes(sheets), synth.xlsx_bytes(sheets)
    assert a == b and synth.is_xlsx(a)
    seed = b"Date,Meal,Calories,Note\n2025-03-01,Lunch,500,SYNTHETIC FIXTURE\n2025-03-02,Lunch,450,\n"
    with tempfile.TemporaryDirectory() as tmp:
        plain = {h.name: h for h in hostile_inputs(seed, Path(tmp) / "a", ".csv")}
        pol = {h.name: h for h in hostile_inputs(
            seed, Path(tmp) / "b", ".csv",
            FuzzPolicy(csv=True, xlsx=True, want={"zip_two_members": "tolerate"},
                       codes={"empty": ("unsupported_format",)}, exclude=("gzip_bomb",)), a)}
    assert plain["zip_two_members"].want == "refuse" and "wide_csv" not in plain, "no policy changed HUD-29"
    assert pol["zip_two_members"].want == "tolerate" and pol["empty"].codes == ("unsupported_format",)
    assert "gzip_bomb" not in pol
    for n in ("wide_csv", "csv_quoted_field_bomb", "xlsx_xxe", "xlsx_vba", "xlsx_shared_strings_bomb"):
        assert n in pol, n


def test_fuzz_refusal_codes_are_checked(cases):
    from backend.testing.importkit.fuzz import FuzzPolicy
    rep = Report(out=io.StringIO())
    spec = replace(spec_for(Toy(), cases, True), fuzz_policy=FuzzPolicy(codes={"empty": ("no_such_code",)}))
    run_suite(spec, rep)
    bad = [p for c, k, ok, p in rep.results if c == "<fuzz> empty" and not ok]
    assert bad and "no_such_code" in bad[0][0], rep.results[-3:]


def test_fake_app_conn_takes_qmark_placeholders():
    from backend.testing.importkit.fakedb import FakeAppConn
    db = FakeDB()
    db.seed("t", [{"user_id": 1, "v": "a"}, {"user_id": 2, "v": "b"}])
    with FakeAppConn(db) as conn:
        rows = conn.execute("SELECT v FROM t WHERE user_id = ?", (2,)).fetchall()
    assert rows == [{"v": "b"}], rows


def _run():
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    failed = 0
    with tempfile.TemporaryDirectory(prefix="importkit_meta_") as tmp:
        cases = make_cases(Path(tmp))
        for name, fn in tests:
            try:
                fn(cases) if fn.__code__.co_argcount else fn()
                print(f"  ok   {name}")
            except Exception as e:  # noqa: BLE001
                failed += 1
                print(f"  FAIL {name}: {type(e).__name__}: {e}")
    print(f"{len(tests) - failed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
