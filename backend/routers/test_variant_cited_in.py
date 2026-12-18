#!/usr/bin/env python3
"""The variant page's "Cited in" (HUD-367 step 4): the person's insights
whose sources cite the rsID, as id, title, domain and tier only.

Against an in-memory SQLite copy of the two tables it reads (dna_insights,
user_preferences), through the real disclosure module:

  - an insight citing the rsID is listed; one citing rs12 is not listed on
    rs1 (exact match, not a substring);
  - another person's insight never is;
  - an insight about APOE is dropped while APOE is hidden or not yet
    chosen, and listed once the person chose to see it;
  - only id, title, domain and evidence_tier cross: no verdict;
  - QA's and security's probes: APOE only in the body, rs429358 only in
    data_refs, a hidden linked rsID among the sources, a gated score id on a
    source: each dropped under hide, ask and no preference, listed under
    show, and always the answer /api/dna/insights gives;
  - through _variant_detail itself: a normal variant carries the list, a
    hidden APOE site and a variant without an rsID carry none, and a failed
    lookup is null rather than an empty list.

The query on a real Postgres: test_variant_cited_in_pg.py.

    .venv/bin/python backend/routers/test_variant_cited_in.py
"""

import json
import os
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from backend.routers import variants as V  # noqa: E402
from backend.services import disclosure as DISC  # noqa: E402
from backend.models.variant import CitedInsight, VariantDetail  # noqa: E402

failures = []
ME, OTHER = 7, 8
RSID = "rs1801133"


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}{'' if cond else f'  {detail}'}")
    if not cond:
        failures.append(name)


def db(preference=None):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("""CREATE TABLE dna_insights (id INTEGER PRIMARY KEY, user_id INTEGER, domain TEXT, title TEXT,
        verdict TEXT, summary TEXT, body TEXT, action TEXT, technical_detail TEXT, what_would_change TEXT,
        sources TEXT, data_refs TEXT, evidence_tier TEXT, apoe_disclosure_at_generation TEXT, rank INTEGER)""")
    conn.execute("CREATE TABLE user_preferences (user_id INTEGER, key TEXT, value TEXT)")
    if preference:
        conn.execute("INSERT INTO user_preferences VALUES (?, ?, ?)",
                     [ME, DISC.TOPICS["apoe"], json.dumps(preference)])

    def add(id_, user, title, rsids, domain="nutrition-fitness", tier="T2", verdict="Fixture verdict", rank=1,
            body="Fixture body."):
        conn.execute("INSERT INTO dna_insights VALUES (?, ?, ?, ?, ?, ?, ?, NULL, NULL, NULL, ?, '[]', ?, NULL, ?)",
                     [id_, user, domain, title, verdict, "Fixture lead.", body,
                      json.dumps([{"rsid": r, "source": "ClinVar", "tier": tier} for r in rsids]), tier, rank])

    add(1, ME, "Folate metabolism", [RSID, "rs1801131"], verdict="VERDICT-ONE")
    add(2, ME, "Homocysteine", ["RS1801133"], domain="heart-metabolic", tier=None, rank=2)
    add(3, ME, "Something else", ["rs18011330"])  # a longer rsID: not a citation of RSID
    add(4, OTHER, "Another person's insight", [RSID])
    add(5, ME, "Alzheimer's disease risk (APOE)", [RSID, "rs429358"], domain="brain", tier="T1", rank=0,
        body="APOE ε4 and dementia.")
    return conn


def cited(conn, user=ME):
    return V._cited_in(conn, user, RSID, DISC.apoe_hidden(conn, user))


def test_listed_and_scoped():
    out = cited(db("show"))
    ids = [c.id for c in out]
    check("the insights citing the rsID are listed, in rank order", ids == [5, 1, 2], ids)
    check("an rsID that merely contains this one is not a citation", 3 not in ids, ids)
    check("another person's insight is never listed", 4 not in ids, ids)
    check("only the other person sees theirs", [c.id for c in cited(db("show"), OTHER)] == [4])
    check("rsID match ignores case", 2 in ids)
    check("a missing tier reads T3", next(c for c in out if c.id == 2).evidence_tier == "T3")


def test_only_title_domain_tier():
    out = cited(db("show"))
    check("fields are id, title, domain, evidence_tier",
          set(CitedInsight.model_fields) == {"id", "title", "domain", "evidence_tier"}, list(CitedInsight.model_fields))
    check("no verdict crosses", "VERDICT-ONE" not in repr([c.model_dump() for c in out]))


def test_apoe_dropped_while_hidden():
    for pref in ("hide", "ask", None):
        out = cited(db(pref))
        ids = [c.id for c in out]
        check(f"{pref or 'no preference'}: the APOE insight is dropped", 5 not in ids, ids)
        check(f"{pref or 'no preference'}: the others stay", ids == [1, 2], ids)
    check("show: the APOE insight is listed", 5 in [c.id for c in cited(db("show"))])


# ── The disclosure probes (QA and security, HUD-367 review) ─────────────────
# Each insight has a neutral title and cites the variant; the only APOE in it
# is where the case says. Dropped while hidden, listed under show, and always
# the same answer /api/dna/insights gives (insight_is_apoe on the same row).

HID = sorted(DISC._HIDDEN_RSID_SET - {"rs429358", "rs7412"})[0]
PGS = sorted(DISC.APOE_PGS_IDS)[0]
PROBES = [
    # name, sources, body, data_refs
    ("APOE only in body", [{"rsid": RSID}], "Placeholder text naming APOE ε4.", "[]"),
    ("rs429358 only in data_refs", [{"rsid": RSID}], "Neutral text.", json.dumps([{"rsid": "rs429358"}])),
    ("sources also cite a hidden linked rsID", [{"rsid": RSID}, {"rsid": HID}], "Neutral text.", "[]"),
    ("a gated score id on a source (HUD-388)", [{"rsid": RSID, "pgs_id": PGS, "source": "PRS"}], "Neutral text.", "[]"),
]


def probe_db(preference, sources, body, data_refs):
    conn = db(preference)
    conn.execute("DELETE FROM dna_insights")
    conn.execute("INSERT INTO dna_insights VALUES (90, ?, 'other', 'Neutral finding', 'v', 's', ?, NULL, NULL, NULL, "
                 "?, ?, 'T2', NULL, 1)", [ME, body, json.dumps(sources), data_refs])
    return conn


def test_disclosure_probes():
    for name, sources, body, refs in PROBES:
        for pref in ("hide", "ask", None, "show"):
            conn = probe_db(pref, sources, body, refs)
            listed = [c.id for c in cited(conn)]
            row = conn.execute("SELECT * FROM dna_insights").fetchone()
            on_dna = not DISC.apoe_hidden(conn, ME) or not DISC.insight_is_apoe(row)
            want = pref == "show"
            check(f"{name}, {pref or 'no preference'}: {'listed' if want else 'dropped'}",
                  (listed == [90]) == want, listed)
            check(f"{name}, {pref or 'no preference'}: same answer as /api/dna/insights",
                  (listed == [90]) == on_dna, (listed, on_dna))


# ── Through _variant_detail (QA, HUD-367 review) ─────────────────────────────

class _Row(dict):
    """A result row: any column the builder asks for that the fixture
    doesn't set reads None, as a NULL would."""
    def __getitem__(self, k):
        return dict.get(self, k)


class _Cur:
    def __init__(self, rows):
        self.rows = rows

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return self.rows


class _Conn:
    """The variant lookup answers from a fixture row; dna_insights and
    user_preferences from the real SQLite; anything else (PharmGKB, GWAS,
    ClinVar positions, genome sources) finds nothing. `fail_insights`
    makes the cited-in query raise."""
    def __init__(self, real, variant, fail_insights=False):
        self.real, self.variant, self.fail = real, variant, fail_insights

    def execute(self, sql, params=None):
        if "FROM variants v" in sql:
            return _Cur([_Row(self.variant)])
        if "FROM dna_insights" in sql:
            if self.fail:
                raise RuntimeError("fixture: cited-in lookup failed")
            return self.real.execute(sql, params or [])
        if "user_preferences" in sql:
            return self.real.execute(sql, params or [])
        return _Cur([])


def variant_row(rsid=RSID, chrom="chr1", pos=11796321):
    return {"id": 41, "user_id": ME, "chrom": chrom, "pos": pos, "rsid": rsid, "ref": "G", "alt": "A",
            "genotype": "G/A", "zygosity": "heterozygous", "depth": 38, "qual": 99}


def detail(conn, label=RSID):
    return V._variant_detail(conn, ME, " WHERE v.user_id = ? AND v.rsid = ?", [ME, label], label)


def test_variant_detail_behavior():
    d = detail(_Conn(db("show"), variant_row()))
    want = [c.model_dump() for c in cited(db("show"))]
    check("a normal variant returns _cited_in's list", [c.model_dump() for c in d.cited_in or []] == want and want,
          d.cited_in)
    d = detail(_Conn(db("hide"), variant_row()))
    check("under hide the APOE insight is not in the detail", 5 not in [c.id for c in d.cited_in or []], d.cited_in)
    d = detail(_Conn(db("show"), variant_row(), fail_insights=True))
    check("a failed lookup returns null, not []", d.cited_in is None, d.cited_in)
    for pref in ("hide", "ask"):
        d = detail(_Conn(db(pref), variant_row("rs429358", "chr19", 44908684)), "rs429358")
        check(f"{pref}: a hidden APOE site returns no cited_in", d.hidden_by_preference and d.cited_in is None,
              (d.hidden_by_preference, d.cited_in))
    d = detail(_Conn(db("show"), variant_row(rsid=None)), "41")
    check("no rsID: no cited_in", d.cited_in is None, d.cited_in)
    check("cited_in is additive and optional", VariantDetail.model_fields["cited_in"].default is None)


def _run():
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(f"\n{name}")
            fn()
    if failures:
        print(f"\n{len(failures)} failed")
        return 1
    print("\nall passed")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
