# importkit: one test harness for every importer

Every importer (23andMe/Ancestry, MyFitnessPal/Cronometer/MacroFactor
nutrition exports; Strong workouts next) implements `backend/services/imports/contract.py`:

    detect(path, head)      -> format id | None
    parse(path, ctx)        -> ParseResult     pure: no DB, no network
    load(conn, result, ctx) -> ImportSummary   the only stage that writes

The kit runs any such importer over its fixture cases and holds it to the
rules every importer owes (spec `docs/plans/hud-29-array-import.md` §6.3):

| check | what fails it |
|---|---|
| `detect` | the case's file not recognized, or a format not in `FORMATS` |
| `parse` | a bare exception on a valid file, or refusing one |
| `deterministic` | two parses of one file differ |
| `reconcile` | `parsed != stored + Σ skipped`, a reason outside the closed set, `stored` not matching the records |
| `owner` | a record not owned by `ctx.user_id`, a table missing from the registry in `mcp_server/dna_server.py`, output that changes when only the user changes |
| `keys` | duplicate `Record.key`s, a key that isn't the declared fields, a `source_line` outside the file |
| `normalized` | naive datetimes, NaN, untrimmed or multi-line strings, markup or spreadsheet formulas stored, a declared unit validator failing |
| `golden` | the output differs from `expected.json` |
| `load_owner` | a load that writes someone else's rows, an unregistered table, leaves writes uncommitted |
| `idempotent` | importing the same file twice changes the person's data (refusing with `WouldOverwrite` is fine) |
| `atomic` | a database error half-way through a load leaves anything committed, or is swallowed |
| `malformed` | an expected refusal not raised as the right `ImportError` subclass, a message over 300 characters, or one that quotes the file |
| `fuzz` | any of ~22 hostile inputs built at run time (empty, BOM, binary, NUL, UTF-16, Latin-1, mixed newlines, formula/HTML cells, a 50 MB line, truncated gzip, gzip and zip bombs, `../`, absolute, symlink, encrypted, nested, empty, two- and nine-member zips) crashing the importer, being accepted, blowing the memory ceiling, or writing outside the upload |
| `guard` | anything under `fixtures/` that looks like a real person's data: no SYNTHETIC FIXTURE marker, a real vendor header, genome-sized row counts, family names, emails, UK postcodes, a vendored file without source, hash and license |

`test_importkit.py` is the kit's own test: a correct toy importer passes
every check, and one broken copy per check fails that check. If you add a
check, add its broken toy there.

A test run never touches the network (`bootstrap.py` blocks sockets) or a
real database: `load` gets `fakedb.FakeConn`, an in-memory Postgres
stand-in with real transactions that understands the SQL loaders write
(simple SELECT/INSERT/UPDATE/DELETE, `ON CONFLICT`, `RETURNING`, COPY,
`execute_values`). Anything else (a join, an `OR`, a CTE) goes to your
spec's `responder`, or raises `Unsupported` naming the statement. That is
on purpose: a statement silently ignored would make every check after it
meaningless.

## Plugging in a new importer

Say a MyFitnessPal CSV importer lives in
`backend/services/imports/myfitnesspal.py` with `FORMATS`, `detect`, `parse`
and `load`, writing `food_log` rows.

1. Cases: `fixtures/imports/myfitnesspal/<case>/` with the input file and a
   `case.json`:

   ```json
   {
    "provenance": {"kind": "synthetic", "generator": "scripts/gen_mfp_fixtures.py"},
    "input": "input.csv",
    "filename": "Nutrition-Summary.csv",
    "detect": {"contains": "myfitnesspal"},
    "expect": {"outcome": "ok"},
    "oracle": {"rows": 14}
   }
   ```

   `expect` is `{"outcome": "ok"}`, `{"outcome": "error", "error": "MalformedInput"}`
   or `{"outcome": "any"}`. `detect` is `{"contains": "…"}` (or a list of
   acceptable substrings), `null` (must not be detected) or `{"any": true}`.
   A case may also set `"tz"` (the person's zone, `ctx.tz`) and `"options"`
   (`ctx.options`, e.g. per-day conflict choices). Every synthetic input
   carries `SYNTHETIC FIXTURE` near the top (in a CSV, a text cell is fine;
   in a workbook, a shared string), or the guard fails it. A vendored input
   names `source`, `sha256` and a `license` file beside it.

2. The test, `fixtures/imports/myfitnesspal/test_import_myfitnesspal.py`:

   ```python
   #!/usr/bin/env python3
   import sys
   from pathlib import Path
   sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
   from backend.testing.importkit import ImporterSpec, run_suite

   SPEC = ImporterSpec(
       domain="myfitnesspal",
       importer="backend.services.imports.myfitnesspal",
       reasons=frozenset({"invalid_row", "duplicate", "empty_meal"}),
       accepts=("csv", "zip"),
       key={"food_log": ("user_id", "date", "meal", "food")},
       units={"food_log.calories": lambda v: None if 0 <= v < 20000 else "kcal out of range"},
       fuzz_seed="basic",
   )

   if __name__ == "__main__":
       sys.exit(run_suite(SPEC))
   ```

3. Run it, then write the goldens once the output is right:

   ```
   .venv/bin/python fixtures/imports/myfitnesspal/test_import_myfitnesspal.py
   IMPORTKIT_UPDATE=1 .venv/bin/python fixtures/imports/myfitnesspal/test_import_myfitnesspal.py
   git diff fixtures/imports/myfitnesspal   # read it against the oracle before committing
   ```

   `IMPORTKIT_UPDATE=1` is refused under `CI`.

`scripts/test.sh` discovers the new `test_import_*.py` by itself; the
meta-test fails if a `fixtures/imports/<domain>/` has no test file.

## Goldens are not the oracle

A golden is the importer's own output, frozen. It catches a change nobody
meant to make; it cannot catch a bug that was there when it was written.
So each domain also supplies an `oracle(case, result, ctx)` that judges the
output against rules written independently of the importer, usually from
expectations its fixture generator puts in `case.json`. The genome_array
domain (`fixtures/imports/genome_array/genome_support.py`) is the worked
example: per-site expectations from the geneticist's table and spec §4.3,
an independent chain reader and FASTA slice, load scenarios against a seeded
`FakeDB`, and a check that the fixture generator reproduces every committed
file byte for byte.

## `ImporterSpec` fields

`domain`, `importer` (dotted path or an object), `reasons` (closed skip
set) are required. Optional: `providers` (a fresh `ctx.providers` per run),
`key`, `units`, `accepts`, `counted` (which records `summary.stored`
counts), `oracle`, `seed_db` (rows present before a load), `scenario`
(checks for cases with a `"load": {"scenario": …}`), `responder`,
`patches` (`[(module, attr, value)]` during load, e.g. to stub a
post-import hook), `volatile` (columns ignored when comparing state),
`fuzz_seed`, `suite_checks` (`[(name, fn)]` run once), `registry`
(defaults to the MCP table registry), `fuzz_policy` (a `fuzz.FuzzPolicy`:
per-input `want` overrides, the refusal `codes` each must carry, the CSV
record-cap inputs, and with `fuzz_xlsx_seed` the hostile workbooks: XXE,
billion laughs, shared-strings bomb, VBA, external links, nested archives,
huge `<dimension>`, nine sheets), `raw_text` (stored free text keeps
formula-looking and markup text as written; escaping is the output's job).

`synth.xlsx_bytes` writes byte-reproducible workbooks (strings, numbers,
`XDate`/`XTime`/`XDateTime` serials, `XFormula` cells without a cached
value) without openpyxl. `fakedb.FakeAppConn` is the app's `?`-placeholder,
dict-row connection over a `FakeDB`, for code that takes `get_db_context()`'s
connection rather than a raw one.

The nutrition domain (`fixtures/imports/nutrition`, generated by
`scripts/gen_nutrition_fixtures.py`) is the second worked example: complete
per-row expectations, a load into the fake for `created_at`, twelve load
scenarios, and the CSV and xlsx fuzz under a policy.
