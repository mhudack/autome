#!/usr/bin/env python3
"""The APOE LD position list and how rows are matched to it (HUD-109 §2,
§9.1–6).

  1. backend/data/apoe/hidden_positions.tsv parses, its body hash matches
     its header, it is GRCh38 chr19 and sorted, and every fixture the
     geneticist named (spec §2.5) is on it.
  2. Offline, the list is exactly {records in ld_table.tsv.gz with max
     r² >= 0.2, or PPV >= 0.8 with >= 10 carriers} ∪ the APOE gene ±1 kb ∪
     the named sites. A record with r² >= 0.2 missing from it fails here.
  3. With APOE_LD_RECOMPUTE=1, scripts/apoe_ld_positions.py reruns from the
     1000 Genomes VCF and dbSNP and the output must match byte for byte
     (generated_on aside). Opt-in: it needs bcftools and network. Without
     network under ./scripts/test.sh it says why and passes; run directly,
     it fails.
  4. Matching: an indel written another way, a listed site whose ID is
     ".", and an rsID lookup of a listed proxy with and without a row.
  5. Visibility with APOE hidden: a TOMM40 position that predicts nothing
     is visible, APOC2 and NECTIN2 pages are served, the APOE page and any
     position in the gene ±1 kb are hidden, and TOMM40's count leaves the
     listed positions out.
  6. A corrupted or missing list hides the whole 44.4–45.4 Mb window.

    .venv/bin/python backend/services/test_apoe_ld_positions.py
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import types

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "mcp_server"))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
os.environ.setdefault("JWT_SECRET_KEY", "test-secret")

from backend.services import disclosure as DISC  # noqa: E402
import apoe_ld_positions as L  # noqa: E402

DATA = os.path.join(ROOT, "backend", "data", "apoe")
LIST = os.path.join(DATA, "hidden_positions.tsv")
TABLE = os.path.join(DATA, "ld_table.tsv.gz")

# Spec §2.5, GRCh38.
DEFINING = {44908684: "rs429358", 44908822: "rs7412"}
E4_PROXIES = {44906745: "rs769449", 44919689: "rs4420638", 44919589: "rs56131196", 44918903: "rs12721051",
              44903416: "rs10119", 44917997: "rs12721046", 44912456: "rs10414043", 44912678: "rs7256200",
              44888997: "rs6857", 44923868: "rs111789331", 44892887: "rs11556505", 44892362: "rs2075650",
              44891079: "rs71352238", 44892652: "rs34404554", 44884339: "rs12972970", 44884202: "rs12972156",
              44893408: "rs59007384", 44912921: "rs483082", 44914381: "rs11568822", 44915533: "rs5117",
              44892962: "rs157582", 44891712: "rs184017", 44887076: "rs283815"}
E2_PROXIES = {44909976: "rs1065853", 44912383: "rs445925", 44886339: "rs7254892", 44905579: "rs405509"}
UNNAMED = (44728895, 44740135, 44848259)          # two AMR ε2 proxies outside 44.8–45.0; the PPV case

_fails: list[str] = []


def check(name: str, ok: bool, detail=None) -> None:
    if ok:
        print(f"  ok   {name}")
    else:
        _fails.append(name)
        print(f"  FAIL {name}" + (f": {str(detail)[:400]}" if detail is not None else ""))


def _read(path: str, opener=open) -> tuple[dict, list[str], str]:
    with opener(path, "rt", encoding="utf-8") as f:
        text = f.read()
    lines = text.splitlines(keepends=True)
    meta, n = {}, 0
    while n < len(lines) and lines[n].startswith("## "):
        k, _, v = lines[n][3:].rstrip("\n").partition("=")
        meta[k] = v
        n += 1
    body = "".join(lines[n:])
    return meta, body.splitlines(), body


def _table() -> list[dict]:
    meta, rows, _ = _read(TABLE, gzip.open)
    cols = rows[0].split("\t")
    out = []
    for line in rows[1:]:
        c = dict(zip(cols, line.split("\t")))
        out.append({"pos": int(c["pos"]), "ref": c["ref"], "alt": c["alt"], "max_r2": float(c["max_r2"]),
                    "max_ppv": float(c["max_ppv"]), "ppv_n": int(c["ppv_n"])})
    return out


def test_1_list_parses_hashes_and_carries_the_fixtures():
    print("1. the list")
    meta, rows, body = _read(LIST)
    check("body hash matches the header", hashlib.sha256(body.encode()).hexdigest() == meta.get("body_sha256"))
    check("GRCh38", meta.get("build") == "GRCh38")
    check("provenance: VCF, samples, dbSNP, input hash, thresholds, command, generated_on",
          all(k in meta for k in ("vcf", "samples", "dbsnp", "input_sha256", "rule", "command", "generated_on")),
          sorted(meta))
    lst = DISC.HIDDEN_LIST
    check("disclosure loads it (not the fail-closed window)", lst["ok"] and lst["error"] is None, lst["error"])
    recs = lst["records"]
    check("every row is chr19 and sorted", rows[0].split("\t")[0] == "chrom"
          and all(r.split("\t")[0] == "chr19" for r in rows[1:])
          and [(r["pos"], r["ref"], r["alt"]) for r in recs] == sorted((r["pos"], r["ref"], r["alt"]) for r in recs))
    by_pos: dict[int, list] = {}
    for r in recs:
        by_pos.setdefault(r["pos"], []).append(r)
    for pos, rsid in {**DEFINING, **E4_PROXIES, **E2_PROXIES}.items():
        check(f"{rsid} {pos} is listed", any(r["rsid"] == rsid for r in by_pos.get(pos, [])), by_pos.get(pos))
    for pos in UNNAMED:
        check(f"chr19:{pos} is listed", pos in by_pos)
    check("44848259 C>G is there on PPV alone", [r["reason"] for r in by_pos.get(44848259, [])] == ["ppv"])
    check("TOMM40 '523 poly-T rs10524523 is listed (by name: the panel drops it)",
          any(r["rsid"] == "rs10524523" for r in recs) and DISC.position_hidden("chr19", 44899800))
    gene = [p for p in range(DISC.APOE_GENE_SPAN[0], DISC.APOE_GENE_SPAN[1] + 1, 97)]
    check("every position in the APOE gene ±1 kb is hidden", all(DISC.position_hidden("chr19", p) for p in gene))
    for rsid in DISC.APOE_PROXY_RSIDS + DISC.APOE_RSIDS:
        check(f"HUD-66's {rsid} is in HIDDEN_RSIDS", rsid in DISC.HIDDEN_RSIDS)


def test_2_list_equals_the_rule_over_the_table():
    print("2. the list is the rule applied to the table")
    tmeta, _, tbody = _read(TABLE, gzip.open)
    lmeta, _, _ = _read(LIST)
    check("the table's body hash matches its header",
          hashlib.sha256(tbody.encode()).hexdigest() == tmeta.get("body_sha256"))
    check("list and table come from the same input", tmeta.get("input_sha256") == lmeta.get("input_sha256"))
    table = _table()
    lo, hi = DISC.APOE_GENE_SPAN
    want = set()
    for r in table:
        end = r["pos"] + len(r["ref"]) - 1
        if (r["max_r2"] >= 0.2 or (r["max_ppv"] >= 0.8 and r["ppv_n"] >= 10) or (r["pos"] <= hi and end >= lo)):
            want.add((r["pos"], r["ref"], r["alt"]))
    named = {(p, ref, ".") for p, ref, _ in L.NAMED}
    got = {(r["pos"], r["ref"], r["alt"]) for r in DISC.HIDDEN_LIST["records"]}
    missing_r2 = sorted(k for k in want - got if any(t["max_r2"] >= 0.2 for t in table if (t["pos"], t["ref"], t["alt"]) == k))
    check("no record with r² >= 0.2 is missing", not missing_r2, missing_r2[:10])
    check("list == rule(table) ∪ named", got == want | named, (sorted(want - got)[:5], sorted(got - want - named)[:5]))
    check("a record in the window that meets no criterion is not listed",
          any((r["pos"], r["ref"], r["alt"]) not in got for r in table))


def test_3_recompute_matches_byte_for_byte():
    print("3. recompute (APOE_LD_RECOMPUTE=1)")
    if os.environ.get("APOE_LD_RECOMPUTE") != "1":
        print("  skip opt-in: set APOE_LD_RECOMPUTE=1 to rebuild from 1000 Genomes and dbSNP and diff")
        return
    lmeta, _, _ = _read(LIST)
    out = tempfile.mkdtemp()
    run = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "apoe_ld_positions.py"), "--out", out,
                          "--generated-on", lmeta["generated_on"]], capture_output=True, text=True, timeout=1800)
    if run.returncode != 0:
        reason = (run.stderr or run.stdout).strip().splitlines()[-1:] or ["unknown"]
        if os.environ.get("FULLDNA_TEST_SUITE") == "1":
            print(f"  needs bcftools and network to 1000 Genomes and NCBI; run where they are ({reason[0][:200]})")
            return
        check("the rebuild ran", False, reason)
        return
    with open(os.path.join(out, "hidden_positions.tsv"), "rb") as a, open(LIST, "rb") as b:
        check("hidden_positions.tsv rebuilds byte for byte", a.read() == b.read())
    with gzip.open(os.path.join(out, "ld_table.tsv.gz")) as a, gzip.open(TABLE) as b:
        check("ld_table.tsv.gz rebuilds byte for byte", a.read() == b.read())


# ── 4, 5: matching and visibility ────────────────────────────────────────────

def _tools(value):
    """The MCP fixture (mcp_server/test_mcp_tenancy.py) with the preference set."""
    import test_mcp_tenancy as T
    conn = T._seed_dna()
    conn.execute("DELETE FROM user_preferences")
    if value:
        conn.execute("INSERT INTO user_preferences (user_id, key, value) VALUES (1, ?, ?)",
                     (DISC.APOE_PREF_KEY, json.dumps(value)))
    conn.commit()
    T._clear_caller()
    return T, conn


def _tool(T, name, args):
    resp = T._call(name, args, T.ALICE)
    text = resp["result"]["content"][0]["text"]
    try:
        return json.loads(text)
    except ValueError:
        return text


def test_4_matching():
    print("4. matching")
    # rs11568822: 44914381 C>CTTCG in the panel, 44914382 in Ensembl.
    for pos, ref, alt in ((44914382, "C", "CTTCG"), (44914381, "C", "CTTCG"), (44914382, "G", "GTTCG")):
        check(f"rs11568822 written as {pos} {ref}>{alt} is hidden",
              DISC.row_is_apoe({"chrom": "chr19", "pos": pos, "ref": ref, "alt": alt, "rsid": "."}))
    check("a listed site with ID '.' is hidden",
          DISC.row_is_apoe({"chrom": "19", "pos": 44740135, "ref": "A", "alt": "AAT", "rsid": "."}))
    check("a deletion whose span covers rs429358 is hidden",
          DISC.is_apoe_site("chr19", 44908680, ".", ref="A" * 10))
    check("a multi-base REF anywhere in the list's hull is hidden (the superset SQL can afford)",
          DISC.position_hidden("chr19", 44800000, "A" * 5) and not DISC.position_hidden("chr19", 44800000))
    check("a deletion outside the hull is not", not DISC.position_hidden("chr19", 44700000, "A" * 5))
    # The same in SQL: site_sql with the REF span.
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE v (id INTEGER, chrom TEXT, pos INTEGER, ref TEXT, rsid TEXT)")
    rows = [(1, "chr19", 44914382, "C", "."), (2, "chr19", 44740135, "A", "."), (3, "chr19", 44908680, "A" * 10, "."),
            (4, "chr19", 44800000, "A", "."), (5, "chr1", 44908684, "T", "."), (6, "19", 44905000, "G", "rs1"),
            (7, "chr19", 45300000, "C", "rs62117160"), (8, "chr19", 44800000, "AC", "."),
            (9, "chr19", 44700000, "ACGT", ".")]
    db.executemany("INSERT INTO v VALUES (?, ?, ?, ?, ?)", rows)
    got = {r[0] for r in db.execute(f"SELECT id FROM v WHERE {DISC.site_sql(ref=True)}")}
    py = {r[0] for r in rows if DISC.is_apoe_site(r[1], r[2], r[4], r[3])}
    check("site_sql(ref=True) == is_apoe_site", got == py == {1, 2, 3, 6, 7, 8}, (got, py))
    # rsID lookups, with and without a row.
    T, conn = _tools("ask")
    for args in ({"rsid": "rs62117160"}, {"rsid": "rs41289512"}):
        out = _tool(T, "lookup_variants", {"mode": "site", **args})
        check(f"lookup_variants(site) {args} without a row: hidden_site", isinstance(out, dict) and out.get("status") == DISC.HIDDEN, out)
        out = _tool(T, "lookup_variants", {"mode": "rsid", **args})
        check(f"lookup_variants(rsid) {args} without a row: hidden", isinstance(out, dict) and out.get("call") == DISC.HIDDEN, out)
    conn.execute("INSERT INTO variants VALUES (90, 1, 'alice@example.com', 'rs62117160', 'chr19', 44728895, 'G', 'A', "
                 "'0/1', 'heterozygous', 30)")
    conn.commit()
    a = _tool(T, "lookup_variants", {"mode": "site", "rsid": "rs62117160"})
    b = _tool(T, "lookup_variants", {"mode": "site", "rsid": "rs41289512"})
    check("with a row: the same hidden_site, field for field (apart from the rsID asked)",
          {k: v for k, v in a.items() if k != "rsid"} == {k: v for k, v in b.items() if k != "rsid"}, (a, b))
    out = _tool(T, "lookup_variants", {"mode": "site", "chrom": "chr19", "pos": 44728895})
    check("by position: hidden", out.get("status") == DISC.HIDDEN, out)
    T, conn = _tools("show")
    out = _tool(T, "lookup_variants", {"mode": "rsid", "rsid": "rs62117160"})
    check("shown: the lookup reads the row", isinstance(out, dict) and out.get("call") != DISC.HIDDEN, out)


def _tomm40_quiet() -> dict:
    """A record inside TOMM40 (GRCh38 44,890,569–44,903,689) that predicts
    nothing: max r² < 0.1 and no PPV flag."""
    for r in _table():
        if 44_890_569 <= r["pos"] <= 44_902_000 and r["max_r2"] < 0.1 and not (r["max_ppv"] >= 0.8 and r["ppv_n"] >= 10) \
                and len(r["ref"]) == 1 and len(r["alt"]) == 1 and not DISC.position_hidden("chr19", r["pos"], r["ref"]):
            return r
    raise AssertionError("no quiet TOMM40 record in the table")


class _GeneConn:
    """Enough of a connection for variants.get_by_gene: the gene cache, then
    the visible variants (the SQL gate is checked, the rows are canned)."""

    def __init__(self, variant_rows):
        self.queries: list[str] = []
        self.variant_rows = variant_rows

    def execute(self, sql, params=None):
        self.queries.append(sql)
        rows: list = []
        if "FROM user_preferences" in sql:
            rows = []                                   # no row: "ask", hidden
        elif "FROM user_gene_variants" in sql:
            rows = [{"symbol": params[1].upper(), "variant_id": r["id"], "rsid": r["rsid"]} for r in self.variant_rows]
        elif "FROM variants v" in sql:
            rows = [r for r in self.variant_rows if not DISC.is_apoe_site(r["chrom"], r["pos"], r["rsid"], r["ref"])]
        return types.SimpleNamespace(fetchall=lambda: rows, fetchone=lambda: rows[0] if rows else None)


def _variant(i, pos, rsid="."):
    base = {k: None for k in ("qual", "magnitude", "repute", "summary", "magnitude_source", "site_magnitude",
                              "clinical_significance", "clinvar_phenotype", "review_status", "review_stars")}
    return {**base, "id": i, "chrom": "chr19", "pos": pos, "rsid": rsid, "ref": "A", "alt": "G",
            "genotype": "0/1", "zygosity": "heterozygous", "depth": 30}


def test_5_visibility_while_hidden():
    print("5. visibility with APOE hidden")
    from fastapi import HTTPException
    from backend.routers import variants as V
    quiet = _tomm40_quiet()
    check(f"a quiet TOMM40 position ({quiet['pos']}, r² {quiet['max_r2']}) is visible",
          not DISC.row_is_apoe({"chrom": "chr19", "pos": quiet["pos"], "ref": quiet["ref"], "gene": "TOMM40"}))

    class U:
        user_id = 1
    old = V._pharmgkb_for if hasattr(V, "_pharmgkb_for") else None
    for gene, pos in (("APOC2", 44946000), ("NECTIN2", 44850000)):
        assert not DISC.position_hidden("chr19", pos), pos
        c = _GeneConn([_variant(1, pos, "rsX"), _variant(2, 44908684, "rs429358")])
        try:
            page = V.get_by_gene(gene, user=U(), conn=c)
        except Exception as e:  # noqa: BLE001
            page = {"error": repr(e)}
        ok = isinstance(page, dict) and not page.get("hidden_by_preference") and [v["pos"] for v in page.get("variants", [])] == [pos]
        check(f"{gene} page is served with its visible rows only", ok, page)
        check(f"{gene} page's variant query carries the position gate",
              any("FROM variants v" in q and f"BETWEEN {DISC.APOE_GENE_SPAN[0]}" in q for q in c.queries))
    page = V.get_by_gene("APOE", user=U(), conn=_GeneConn([]))
    check("the APOE page reads hidden_by_preference (no rows needed)", page.get("hidden_by_preference") is True, page)
    try:
        V.get_by_gene("TOMM40", user=U(), conn=_GeneConn([_variant(3, 44906745, "rs769449")]))
        check("a gene whose rows are all hidden answers 404, as for no rows", False)
    except HTTPException as e:
        check("a gene whose rows are all hidden answers 404, as for no rows", e.status_code == 404)
    if old is not None:
        V._pharmgkb_for = old
    # TOMM40's count: visible rows only.
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE variants (id INTEGER PRIMARY KEY, user_id INTEGER, chrom TEXT, pos INTEGER, ref TEXT, rsid TEXT);
        CREATE TABLE user_gene_variants (user_id INTEGER, symbol TEXT, variant_id INTEGER, rsid TEXT);
        CREATE TABLE snpedia_annotations (rsid TEXT, magnitude REAL);
        CREATE TABLE user_gene_variant_counts (user_id INTEGER, symbol TEXT, variant_count INTEGER);
    """)
    db.executemany("INSERT INTO variants VALUES (?, 1, 'chr19', ?, 'A', ?)",
                   [(1, quiet["pos"], "rsQ"), (2, 44906745, "rs769449"), (3, 44892362, "rs2075650"),
                    (4, 44898000 if not DISC.position_hidden("chr19", 44898000) else quiet["pos"] + 1, "rsR")])
    db.executemany("INSERT INTO user_gene_variants VALUES (1, 'TOMM40', ?, ?)",
                   [(1, "rsQ"), (2, "rs769449"), (3, "rs2075650"), (4, "rsR")])
    db.executemany("INSERT INTO snpedia_annotations VALUES (?, ?)", [("rs769449", 3.5), ("rsQ", 1.0)])
    db.execute("INSERT INTO user_gene_variant_counts VALUES (1, 'TOMM40', 4), (1, 'BRCA2', 3)")
    seen = DISC.visible_gene_counts(db, 1, ["TOMM40"])
    check("TOMM40's count leaves the listed positions out (2 of 4), and its magnitude too",
          seen == {"TOMM40": {"n": 2, "max_magnitude": 1.0}}, seen)
    cond = DISC.SQL_GATED["user_gene_variant_counts"][0]
    left = {r[0] for r in db.execute(f"SELECT symbol FROM user_gene_variant_counts WHERE NOT COALESCE(({cond}), 0 = 1)")}
    check("the stored TOMM40 count (which counted hidden rows) stays hidden in SQL", left == {"BRCA2"}, left)
    check("aggregate genes come from the list's header (dbSNP genes at listed positions)",
          {"TOMM40", "NECTIN2", "APOC1", "BCAM", "CLPTM1"} <= set(DISC.AGGREGATE_GENES or ()), DISC.AGGREGATE_GENES)


# ── 6: fail closed ───────────────────────────────────────────────────────────

def _disclosure_with_list(path: str) -> types.ModuleType:
    """A fresh copy of disclosure.py reading `path` as its list, as the
    module itself would at import."""
    src_path = os.path.join(ROOT, "backend", "services", "disclosure.py")
    with open(src_path, encoding="utf-8") as f:
        src = f.read()
    marker = "HIDDEN_LIST = load_hidden_list()"
    assert src.count(marker) == 1
    src = src.replace(marker, f"HIDDEN_LIST = load_hidden_list({path!r})")
    mod = types.ModuleType("disclosure_copy")
    mod.__file__ = src_path
    mod.__package__ = "backend.services"
    exec(compile(src, src_path, "exec"), mod.__dict__)
    return mod


def test_6_a_bad_list_hides_the_whole_window():
    print("6. fail closed")
    with open(LIST, encoding="utf-8") as f:
        good = f.read()
    tmp = tempfile.mkdtemp()
    cases = {
        "corrupted body": good.replace("rs769449", "rs769448", 1),
        "no header hash": "".join(l for l in good.splitlines(keepends=True) if not l.startswith("## body_sha256")),
        "garbage": "not a list\n",
    }
    paths = {name: os.path.join(tmp, f"{i}.tsv") for i, name in enumerate(cases)}
    for name, text in cases.items():
        with open(paths[name], "w", encoding="utf-8") as f:
            f.write(text)
    paths["missing file"] = os.path.join(tmp, "absent.tsv")
    for name, path in paths.items():
        got = DISC.load_hidden_list(path)
        check(f"{name}: refused, one span = the whole window",
              not got["ok"] and got["spans"] == (DISC.FAIL_CLOSED_WINDOW,), got["error"])
    mod = _disclosure_with_list(paths["corrupted body"])
    lo, hi = mod.FAIL_CLOSED_WINDOW
    check("the module then hides everything in 44.4–45.4 Mb",
          all(mod.position_hidden("chr19", p) for p in (lo, 44_600_000, 44_800_000, 45_000_000, hi)))
    check("and nothing outside it", not mod.position_hidden("chr19", lo - 1) and not mod.position_hidden("chr19", hi + 1))
    check("and every stored gene aggregate", mod.AGGREGATE_GENES is None and mod.aggregate_is_apoe({"gene": "BRCA2"}))
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE v (chrom TEXT, pos INTEGER, ref TEXT, rsid TEXT)")
    db.executemany("INSERT INTO v VALUES ('chr19', ?, 'A', '.')", [(44_450_000,), (45_390_000,), (45_500_000,)])
    got = [r[0] for r in db.execute(f"SELECT pos FROM v WHERE {mod.site_sql(ref=True)} ORDER BY pos")]
    check("and so does its SQL", got == [44_450_000, 45_390_000], got)
    good_mod = _disclosure_with_list(LIST)
    check("the real list, loaded the same way, is not the window", good_mod.HIDDEN_LIST["ok"]
          and not good_mod.position_hidden("chr19", 44_450_000))


def _rehash(text: str, edit) -> str:
    """The list with its body edited and its header hash recomputed — what
    an attacker who can write the file, but not the code, would ship."""
    lines = text.splitlines(keepends=True)
    head = [l for l in lines if l.startswith("## ") and not l.startswith("## body_sha256=")]
    body = edit("".join(l for l in lines if not l.startswith("## ")))
    return "".join(head) + f"## body_sha256={hashlib.sha256(body.encode()).hexdigest()}\n" + body


def test_7_a_tampered_list_is_refused_even_with_a_good_hash():
    """Security review #3: every field that could reach SQL is validated."""
    print("7. tampered list, hash recomputed")
    with open(LIST, encoding="utf-8") as f:
        good = f.read()
    tmp = tempfile.mkdtemp()
    cases = {
        "a quote in an rsID": lambda b: b.replace("\trs769449\t", "\trs769449') OR ('1'='1\t", 1),
        "a non-base REF": lambda b: b.replace("\t44906745\tG\tA\t", "\t44906745\tG;--\tA\t", 1),
        "a non-base ALT": lambda b: b.replace("\t44906745\tG\tA\t", "\t44906745\tG\tA'\t", 1),
        "an end that disagrees with REF": lambda b: b.replace("44906745\t44906745", "44906745\t44906799", 1),
    }
    for name, edit in cases.items():
        text = _rehash(good, edit)
        assert text != good, name
        path = os.path.join(tmp, f"{abs(hash(name))}.tsv")
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        got = DISC.load_hidden_list(path)
        check(f"{name}: refused, the window instead", not got["ok"] and got["spans"] == (DISC.FAIL_CLOSED_WINDOW,),
              got["error"])
    bad_gene = good.replace("## genes=APOC1,", "## genes=APOC1') OR 1=1 --,", 1)
    path = os.path.join(tmp, "gene.tsv")
    with open(path, "w", encoding="utf-8") as f:
        f.write(bad_gene)
    got = DISC.load_hidden_list(path)
    check("a bad gene symbol in the header: refused", not got["ok"], got["error"])
    check("an untouched copy, rehashed, still loads", DISC.load_hidden_list(LIST)["ok"])
    check("_in doubles a quote, so no value ends its literal", DISC._in(["a'b"]) == "'a''b'")
    from backend.services.apoe_rsids import FALLBACK_RSIDS
    listed = {r["rsid"] for r in DISC.HIDDEN_LIST["records"] if r["rsid"]}
    check("the static fallback rsIDs are exactly the list's", set(FALLBACK_RSIDS) == listed,
          sorted(set(FALLBACK_RSIDS) ^ listed)[:5])
    check("and the module is what the script would write",
          L.render_rsids_module(good) == open(os.path.join(ROOT, "backend", "services", "apoe_rsids.py")).read())
    refused = DISC.load_hidden_list(os.path.join(tmp, "absent.tsv"))
    check("with the list refused, a listed proxy's rsID is still hidden",
          {"rs62117160", "rs41289512", "rs769449"} <= refused["rsids"])
    check("/health says whether the list loaded (disclosure.list_state)",
          DISC.list_state() == {"ok": True, "records": 430}, DISC.list_state())
    src = open(os.path.join(ROOT, "backend", "main.py"), encoding="utf-8").read()
    check("and /health serves it", '"apoe_list": _apoe_list_state()' in src and "list_state()" in src)


def _run() -> int:
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
            except Exception as e:  # noqa: BLE001
                import traceback
                traceback.print_exc()
                _fails.append(f"{name}: {type(e).__name__}: {e}")
    print(f"\n{'all passed' if not _fails else f'{len(_fails)} failed: ' + ', '.join(_fails[:10])}")
    return 1 if _fails else 0


if __name__ == "__main__":
    sys.exit(_run())
