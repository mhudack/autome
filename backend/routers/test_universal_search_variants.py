#!/usr/bin/env python3
"""The DNA-variants arm of CMD+K search.

It used to be one query: `variants` (5M rows for a genome) LEFT JOIN SNPedia
and ClinVar, then ILIKE across all of it, including `v.rsid ILIKE '%cold%'`.
Nothing could use an index, and "cold" took 34s on prod while every other
source answered in under 30ms.

What keeps it fast, checked here against a fake connection:

  * no query ever runs a pattern match against `variants`. Text matching
    happens on SNPedia (trigram-indexed) and on `user_clinvar_variants` (the
    user's ClinVar hits, ~44k rows); `variants` is only reached by equality.
  * an rsID is looked up exactly, and only when the query is shaped like one.
  * every placeholder has a parameter, with and without pg_trgm.
"""

import os
import re
import sys

os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

from backend.routers import search  # noqa: E402

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        failures.append(name)


class FakeConn:
    def __init__(self, rows_by_table=None):
        self.calls = []
        self.rows_by_table = rows_by_table or {}

    def execute(self, sql, params=()):
        self.calls.append((sql, tuple(params)))
        rows = []
        for table, table_rows in self.rows_by_table.items():
            if re.search(rf"FROM {table}\b", sql):
                rows = table_rows
        return _Cursor(rows)


class _Cursor:
    def __init__(self, rows):
        self.rows = rows

    def fetchall(self):
        return list(self.rows)


def run(query, trgm=True, rows=None):
    search._pg_trgm_available = trgm
    conn = FakeConn(rows)
    results = search._search_dna_variants(conn, "1", query, 10)
    return conn, results


def test_variants_is_never_pattern_matched():
    for trgm in (True, False):
        conn, _ = run("cold", trgm)
        for sql, _params in conn.calls:
            if re.search(r"FROM variants\b", sql):
                check(f"no ILIKE against variants (trgm={trgm})", "ILIKE" not in sql, sql)
        check(f"plain words don't touch variants by rsid (trgm={trgm})",
              not any(re.search(r"FROM variants\b", s) for s, _ in conn.calls))
        check(f"ClinVar comes from the per-user view (trgm={trgm})",
              any("FROM user_clinvar_variants" in s for s, _ in conn.calls))
        check(f"clinvar_annotations is not scanned (trgm={trgm})",
              not any("clinvar_annotations" in s for s, _ in conn.calls))


def test_rsid_is_an_exact_lookup():
    conn, _ = run("RS429358")
    exact = [(s, p) for s, p in conn.calls if re.search(r"FROM variants\b", s)]
    check("an rsID-shaped query looks up variants", len(exact) == 1)
    if exact:
        sql, params = exact[0]
        check("by equality", "rsid = %s" in sql and "ILIKE" not in sql, sql)
        check("lowercased", "rs429358" in params, str(params))


def test_placeholders_match_parameters():
    for trgm in (True, False):
        conn, _ = run("rs1801133", trgm)
        for sql, params in conn.calls:
            check(f"{sql.split('FROM')[1].split()[0]} binds every %s (trgm={trgm})",
                  sql.count("%s") == len(params), f"{sql.count('%s')} vs {len(params)}")


def test_each_placeholder_gets_the_right_value():
    """Postgres binds %s in textual order. A scoring expression interpolated
    ahead of the WHERE once shifted every value one slot, binding '%cold%'
    to user_id; counting placeholders didn't notice."""
    for trgm in (True, False):
        conn, _ = run("rs1801133", trgm)
        for sql, params in conn.calls:
            pieces = sql.split("%s")[:-1]
            table = sql.split("FROM")[1].split()[0]
            for before, value in zip(pieces, params):
                tail = before.rstrip()
                if re.search(r"user_id =$", tail):
                    check(f"{table}: owner slot holds the user id (trgm={trgm})", value == "1", repr(value))
                elif tail.endswith("ILIKE"):
                    check(f"{table}: ILIKE slot holds the pattern (trgm={trgm})",
                          value == "%rs1801133%", repr(value))
                elif tail.endswith("LIMIT"):
                    check(f"{table}: LIMIT slot holds a number (trgm={trgm})", isinstance(value, int), repr(value))


def test_one_result_per_variant():
    snpedia = [{"id": 7, "gene": "MTHFR", "rsid": "rs1801133", "summary": "Reduced folate",
                "clinical_significance": None, "relevance": 0.4}]
    clinvar = [{"id": 7, "gene": "MTHFR", "rsid": "rs1801133", "summary": None,
                "clinical_significance": "drug response", "relevance": 0.9},
               {"id": 9, "gene": None, "rsid": "rs9", "summary": None,
                "clinical_significance": "benign", "relevance": 0.2}]
    _, results = run("mthfr", rows={"snpedia_annotations": snpedia,
                                    "user_clinvar_variants": clinvar})
    check("duplicates merge", [r.id for r in results] == [7, 9], str([r.id for r in results]))
    top = results[0]
    check("keeps the best relevance", top.relevance == 0.9)
    check("keeps SNPedia's summary as the snippet", top.snippet == "Reduced folate", top.snippet)
    check("titled by gene, rsID beneath", top.title == "MTHFR" and top.subtitle == "rs1801133")
    check("no gene falls back to rsID", results[1].title == "rs9" and results[1].subtitle is None)


def _run():
    for t in (test_variants_is_never_pattern_matched, test_rsid_is_an_exact_lookup,
              test_placeholders_match_parameters, test_each_placeholder_gets_the_right_value,
              test_one_result_per_variant):
        print(t.__name__)
        t()
    search._pg_trgm_available = None
    print(f"\n{len(failures)} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
