"""Regression tests for tenancy audit finding 1: MCP answered every caller as
one hardcoded person.

`mcp_post` authenticated the bearer token, resolved it to a User, and then
called `handle_request(body)` — dropping it. The tools recovered an identity
from `WIKI_USER_EMAIL`, a module constant defaulting to alice@example.com, so
whoever opened the session read *and wrote* his record.

These tests run both halves of the fix:

  - dna_server has no identity of its own any more, and raises without one.
  - the HTTP transport carries the authenticated caller all the way to the
    tool, so two callers see two different databases.

The second is the one that matters. A tool that filters by
`current_user_email()` is worth nothing if the transport never sets it.

Pure-stdlib: `python mcp_server/test_mcp_tenancy.py`.
"""

import asyncio
import json
import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# backend.database refuses to import without this. Nothing here touches
# Postgres — every tool runs against the in-memory SQLite seeded below.
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

import dna_server as D  # noqa: E402
from backend.routers.mcp import handle_request  # noqa: E402

ALICE = "alice@example.com"
BOB = "bob@example.com"
# Person ids, as the transport now passes alongside the address.
ALICE_ID, BOB_ID = 1, 2


class _KeepOpen:
    """get_db() hands each tool its own connection and each closes it in a
    finally; these tests share one in-memory DB across calls."""

    def __init__(self, conn):
        self._conn = conn

    def execute(self, query, params=None):
        return self._conn.execute(query, params or ())

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()

    def close(self):
        pass


def _seed():
    # Tools run on the transport's tool thread (HUD-56), not the thread that
    # seeded this; get_db()'s own SQLite connections say the same.
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    conn.row_factory = sqlite3.Row
    # The APOE text conditions call Postgres' regexp_like/regexp_replace.
    from backend.services.disclosure import sqlite_functions
    sqlite_functions(conn)
    conn.executescript(
        """
        CREATE TABLE food_log (
            id INTEGER PRIMARY KEY, user_email TEXT, user_id INTEGER,
            log_date DATE NOT NULL, meal TEXT NOT NULL, food_id INTEGER,
            food_name TEXT NOT NULL, servings REAL NOT NULL DEFAULT 1,
            calories REAL, protein REAL, carbs REAL, fat REAL, fiber REAL,
            sugar REAL, sodium REAL, caffeine REAL, alcohol_drinks REAL,
            created_at TIMESTAMP,
            source TEXT NOT NULL DEFAULT 'fulldna', import_id INTEGER, source_key TEXT,
            source_meal TEXT, granularity TEXT);
        -- Alex sees his APOE result (m170); Alice has not chosen (HUD-66).
        CREATE TABLE user_preferences (
            user_id INTEGER, key TEXT, value TEXT, updated_at TEXT, PRIMARY KEY (user_id, key));
        INSERT INTO user_preferences (user_id, key, value) VALUES (1, 'genome.apoe_disclosure', '"show"');
        """
    )
    conn.executemany(
        "INSERT INTO food_log (id, user_email, user_id, log_date, meal, food_name,"
        " servings, calories, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
        [
            (1, ALICE, ALICE_ID, "2026-08-19", "lunch", "His chicken salad", 1, 450,
             "2026-08-19 12:30:00"),
            (2, BOB, BOB_ID, "2026-08-19", "lunch", "Her soup", 1, 200,
             "2026-08-19 12:35:00"),
        ],
    )
    conn.commit()
    D.get_db = lambda: _KeepOpen(conn)  # noqa: E731
    return conn


def _seed_dna():
    """The genome tables two DNA tools read, with one variant each for Alex
    and Alice at the same site, plus a second ClinVar allele at that
    site so the allele join has something to get wrong."""
    conn = _seed()
    conn.executescript(
        """
        CREATE TABLE variants (
            id INTEGER PRIMARY KEY, user_id INTEGER, user_email TEXT, rsid TEXT,
            chrom TEXT, pos INTEGER, ref TEXT, alt TEXT, genotype TEXT, zygosity TEXT, depth INTEGER);
        CREATE TABLE snpedia_annotations (
            rsid TEXT PRIMARY KEY, magnitude REAL, repute TEXT, summary TEXT);
        CREATE TABLE user_allele_matches (
            id INTEGER PRIMARY KEY, user_id INTEGER, source TEXT, variant_id INTEGER,
            source_id INTEGER, rsid TEXT, strand TEXT, copies INTEGER,
            source_allele TEXT, user_genotype TEXT, source_genotype TEXT,
            magnitude REAL, repute TEXT, summary TEXT, annotation_text TEXT);
        CREATE TABLE clinvar_annotations (
            id INTEGER PRIMARY KEY, rsid TEXT, chrom TEXT, pos INTEGER, ref TEXT, alt TEXT,
            clinical_significance TEXT, review_status TEXT, review_stars INTEGER,
            last_evaluated TEXT, phenotype_list TEXT, gene_symbol TEXT, variation_id INTEGER,
            evidence_tier TEXT, tier_rule TEXT);
        CREATE TABLE pharmgkb_annotations (
            id INTEGER PRIMARY KEY, rsid TEXT, gene TEXT, drug TEXT,
            phenotype_category TEXT, evidence_level TEXT, phenotype TEXT,
            clinical_annotation_id TEXT, evidence_tier TEXT, tier_rule TEXT);
        CREATE TABLE gwas_associations (
            id INTEGER PRIMARY KEY, rsid TEXT, trait TEXT, mapped_trait TEXT,
            mapped_gene TEXT, p_value REAL, or_beta REAL, pubmed_id TEXT,
            risk_allele TEXT, effect_type TEXT, effect_direction TEXT,
            odds_ratio REAL, beta REAL, beta_unit TEXT, first_author TEXT, date TEXT, ci_95 TEXT,
            sample_size TEXT, evidence_tier TEXT, tier_rule TEXT);
        CREATE TABLE dna_insights (
            id INTEGER PRIMARY KEY, user_id INTEGER, rank INTEGER, domain TEXT,
            title TEXT, verdict TEXT, confidence TEXT, body TEXT, action TEXT,
            evidence_tier TEXT, tier_rule TEXT, sources TEXT, data_refs TEXT, generated_at TEXT,
            summary TEXT, technical_detail TEXT);

        INSERT INTO variants VALUES
            (1, 1, 'alice@example.com', 'rs1', 'chr1', 100, 'A', 'G', '0/1', 'heterozygous', 31),
            (2, 2, 'alice@example.com', 'rs1', 'chr1', 100, 'A', 'T', '1/1', 'homozygous_alt', 40),
            (3, 1, 'alice@example.com', 'rs2', 'chr2', 200, 'C', 'T', '0/1', 'heterozygous', 28);
        INSERT INTO snpedia_annotations VALUES
            ('rs1', 4.0, 'bad', 'site-level text'),
            ('rs2', 3.5, 'good', 'another site');
        -- His genotype page for rs1; her binding at the same rsID. His rs2
        -- carries the coffee allele once, sits at an ambiguous strand for
        -- height, and carries the eye-color allele zero times.
        INSERT INTO user_allele_matches
            (user_id, source, variant_id, source_id, rsid, strand, copies,
             source_allele, user_genotype, source_genotype, magnitude, repute, summary)
        VALUES
            (1, 'snpedia', 1, 0, 'rs1', 'forward', NULL, NULL, 'AG', '(A;G)', 4.5, 'bad', 'his page'),
            (2, 'snpedia', 2, 0, 'rs1', 'forward', NULL, NULL, 'TT', '(T;T)', 6.0, 'bad', 'her page'),
            (1, 'gwas', 3, 1, 'rs2', 'forward', 1, 'T', 'CT', NULL, NULL, NULL, NULL),
            (1, 'gwas', 3, 2, 'rs2', 'ambiguous', NULL, 'G', 'CT', NULL, NULL, NULL, NULL),
            (1, 'gwas', 3, 3, 'rs2', 'forward', 0, 'C', 'CT', NULL, NULL, NULL, NULL);
        -- Two ClinVar alleles share rs1: his G is benign, her T is pathogenic.
        INSERT INTO clinvar_annotations VALUES
            (1, 'rs1', 'chr1', 100, 'A', 'G', 'Benign', 'criteria provided, multiple submitters, no conflicts', 2, '2024-01-15', 'not specified', 'GENE1', 11, NULL, NULL),
            (2, 'rs1', 'chr1', 100, 'A', 'T', 'Pathogenic', 'reviewed by expert panel', 3, '2025-06-01', 'A syndrome', 'GENE1', 12, NULL, NULL);
        INSERT INTO gwas_associations VALUES
            (1, 'rs2', 'Coffee intake', 'coffee consumption', 'GENE2', 1e-9, 1.2, '1',
             'rs2-T', 'or', 'increase', 1.2, NULL, NULL, 'Cornelis MC', '2015-08-25', '[1.1-1.3]',
             '91,462 European ancestry individuals', NULL, NULL),
            (2, 'rs2', 'Height', 'body height', 'GENE2', 1e-12, 0.02, '2',
             'rs2-G', 'beta', 'decrease', NULL, -0.02, 'SD', 'Yengo L', '2018-10-15', '[0.01-0.03] SD decrease',
             '693,529 individuals', NULL, NULL),
            (3, 'rs2', 'Eye color', 'eye color measurement', 'GENE2', 1e-20, 2.0, '3',
             'rs2-C', 'or', 'increase', 2.0, NULL, NULL, NULL, NULL, NULL, '1,200 individuals', NULL, NULL);
        INSERT INTO dna_insights VALUES
            (1, 1, 1, 'nutrition', 'Caffeine Metabolism', 'Fast metabolizer', 'moderate', 'His CYP1A2 body', NULL, 'T1', 'seed', '[]', '[]', '2026-09-26', NULL, NULL),
            (2, 2, 1, 'nutrition', 'Caffeine Metabolism', 'Slow metabolizer', 'moderate', 'Her CYP1A2 body', NULL, 'T1', 'seed', '[]', '[]', '2026-09-26', NULL, NULL);
        -- m190: the preference the insight was generated under (NULL: unknown).
        ALTER TABLE dna_insights ADD COLUMN apoe_disclosure_at_generation TEXT;
        """
    )
    conn.commit()
    return conn


def _seed_oura():
    """Two accounts with scores for the same day in all three daily tables."""
    conn = _seed()
    conn.executescript(
        """
        CREATE TABLE oura_daily_sleep (
            id INTEGER PRIMARY KEY, user_id INTEGER, day DATE, score INTEGER);
        CREATE TABLE oura_daily_activity (
            id INTEGER PRIMARY KEY, user_id INTEGER, day DATE, score INTEGER, steps INTEGER);
        CREATE TABLE oura_daily_readiness (
            id INTEGER PRIMARY KEY, user_id INTEGER, day DATE, score INTEGER);
        """
    )
    # `_local_today()` falls back to this zone when there is no location
    # row to read (as here), so seeding "today" this way works whichever
    # real day the tests run on rather than pinning a date that will
    # eventually fall outside get_oura_scores's default 7-day window.
    from datetime import datetime as _dt
    from zoneinfo import ZoneInfo as _ZoneInfo
    day = _dt.now(_ZoneInfo("Europe/London")).date().isoformat()
    conn.executemany("INSERT INTO oura_daily_sleep (user_id, day, score) VALUES (?,?,?)",
                     [(ALICE_ID, day, 70), (BOB_ID, day, 80)])
    conn.executemany("INSERT INTO oura_daily_activity (user_id, day, score, steps) VALUES (?,?,?,?)",
                     [(ALICE_ID, day, 75, 5000), (BOB_ID, day, 95, 9000)])
    conn.executemany("INSERT INTO oura_daily_readiness (user_id, day, score) VALUES (?,?,?)",
                     [(ALICE_ID, day, 65), (BOB_ID, day, 85)])
    conn.commit()
    return conn


def _clear_caller():
    """Unbind whatever a previous test left bound."""
    D._caller_email.set(None)
    D._caller_user_id.set(None)
    D._STDIO_CALLER_EMAIL = None
    D._STDIO_CALLER_USER_ID = None


def _call(tool, args, caller):
    """One JSON-RPC tools/call through the real transport function."""
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": tool, "arguments": args}}
    uid = ALICE_ID if caller == ALICE else BOB_ID
    return asyncio.run(handle_request(body, caller, uid))


def _payload(response):
    return json.loads(response["result"]["content"][0]["text"])


# ─── dna_server has no identity of its own ────────────────────────────────

def test_a_tool_with_no_caller_raises():
    _seed()
    _clear_caller()
    try:
        D.current_user_email()
    except RuntimeError as e:
        assert "no authenticated caller" in str(e)
    else:
        raise AssertionError("current_user_email() answered with no caller bound")


def test_the_old_constant_is_gone():
    """The whole finding was a module constant standing in for the caller."""
    assert not hasattr(D, "WIKI_USER_EMAIL")


def test_the_environment_cannot_name_a_fallback_person():
    """As a library inside the web app, MCP_USER_EMAIL must not be able to
    answer for a request whose identity failed to arrive — otherwise the
    hardcoded default is back with an extra step."""
    _seed()
    _clear_caller()
    os.environ["MCP_USER_EMAIL"] = ALICE
    try:
        try:
            D.current_user_email()
        except RuntimeError:
            pass
        else:
            raise AssertionError("the env var answered for an unidentified caller")
    finally:
        os.environ.pop("MCP_USER_EMAIL", None)


def test_binding_is_undone_by_its_token():
    _seed()
    _clear_caller()
    token = D.set_caller_email(BOB, BOB_ID)
    assert D.current_user_email() == BOB
    D.reset_caller_email(token)
    try:
        D.current_user_email()
    except RuntimeError:
        pass
    else:
        raise AssertionError("identity outlived the request that set it")


# ─── get_oura_scores joined tables on day alone ────────────────────────────
#
# Include user_id in both joins to keep same-day scores separate.

def test_get_oura_scores_does_not_cross_accounts():
    _seed_oura()
    _clear_caller()
    his = _payload(_call("get_biometrics", {"metric": "scores", "days": 1}, ALICE))
    hers = _payload(_call("get_biometrics", {"metric": "scores", "days": 1}, BOB))

    assert len(his) == 1, f"one account's data should join to exactly one row per day, got {his}"
    assert len(hers) == 1, hers
    assert his[0]["readiness_score"] == 65 and his[0]["activity_score"] == 75 and his[0]["steps"] == 5000
    assert hers[0]["readiness_score"] == 85 and hers[0]["activity_score"] == 95 and hers[0]["steps"] == 9000


def test_get_oura_trends_reads_only_the_callers_days():
    """Eleven of its fourteen metrics read the daily tables with no owner,
    so a trend was both people's days interleaved (tenancy audit, Oct 2026)."""
    _seed_oura()
    _clear_caller()
    his = _payload(_call("get_biometrics", {"metric": "trends", "trend_metric": "readiness_score", "days": 2}, ALICE))
    hers = _payload(_call("get_biometrics", {"metric": "trends", "trend_metric": "readiness_score", "days": 2}, BOB))
    his_values = [d["value"] for d in his["data"]]
    hers_values = [d["value"] for d in hers["data"]]
    assert his_values == [65], his
    assert hers_values == [85], hers


def test_exercise_names_are_matched_among_the_callers_own():
    """find_canonical matched any person's spelling, so a partial name
    returned someone else's free-text exercise."""
    conn = _seed()
    conn.executescript(
        """
        CREATE TABLE manual_sets (id INTEGER PRIMARY KEY, user_id INTEGER, workout_id INTEGER,
            exercise_name TEXT, weight REAL, reps INTEGER);
        CREATE TABLE oura_workouts (id TEXT PRIMARY KEY, user_id INTEGER, activity TEXT, day DATE);
        INSERT INTO manual_sets VALUES (1, 2, 1, 'Her Private Physio Routine', 0, 10);
        """
    )
    conn.commit()
    _clear_caller()
    out = _call("get_exercises", {"exercise_name": "Physio"}, ALICE)
    text = out["result"]["content"][0]["text"]
    assert "Her Private Physio Routine" not in text, text
    assert "No exercise found" in text, text


# ─── the transport carries the caller to the tool ─────────────────────────

def test_two_callers_read_two_databases():
    _seed()
    _clear_caller()
    his = _payload(_call("get_nutrition", {"view": "log", "date": "2026-08-19"}, ALICE))
    hers = _payload(_call("get_nutrition", {"view": "log", "date": "2026-08-19"}, BOB))

    his_names = [e["food_name"] for e in his["entries_by_date"]["2026-08-19"]["lunch"]]
    her_names = [e["food_name"] for e in hers["entries_by_date"]["2026-08-19"]["lunch"]]
    assert his_names == ["His chicken salad"]
    assert her_names == ["Her soup"]


def test_a_second_caller_cannot_see_the_first():
    """The bug as Alice would have hit it: connect the MCP server with her
    own token, and read his medical record."""
    _seed()
    _clear_caller()
    hers = _payload(_call("get_nutrition", {"view": "log", "date": "2026-08-19"}, BOB))
    body = json.dumps(hers)
    assert "His chicken salad" not in body
    assert ALICE not in body


def test_a_write_lands_under_the_caller_not_the_constant():
    conn = _seed()
    _clear_caller()
    _call("log_food", {"food_name": "Her porridge", "meal": "breakfast",
                       "calories": 300, "date": "2026-08-19"}, BOB)
    owner = conn.execute(
        "SELECT user_id FROM food_log WHERE food_name = 'Her porridge'"
    ).fetchone()
    assert owner is not None, "the write did not land at all"
    # Writes name the person id now. The address column is left to m100's
    # trigger, which is a Postgres thing and has no counterpart here — hence
    # user_email being nullable in the fixture above.
    assert owner["user_id"] == BOB_ID


def test_identity_does_not_leak_between_requests():
    """Two calls in a row, different callers: the second must not inherit the
    first. This is what the reset in the dispatcher's finally buys."""
    _seed()
    _clear_caller()
    _call("get_nutrition", {"view": "log", "date": "2026-08-19"}, ALICE)
    hers = _payload(_call("get_nutrition", {"view": "log", "date": "2026-08-19"}, BOB))
    names = [e["food_name"] for e in hers["entries_by_date"]["2026-08-19"]["lunch"]]
    assert names == ["Her soup"]
    # And nothing stays bound once the dispatcher is done with it.
    try:
        D.current_user_email()
    except RuntimeError:
        pass
    else:
        raise AssertionError("a caller stayed bound after the request ended")


def test_a_failing_tool_still_unbinds_its_caller():
    _seed()
    _clear_caller()
    resp = _call("get_nutrition", {"view": "log", "date": "not-a-date"}, ALICE)
    assert "error" in resp          # the tool blew up, as it should
    try:
        D.current_user_email()
    except RuntimeError:
        pass
    else:
        raise AssertionError("a failed tool left its caller bound")


# ─── the DNA tools, two callers ───────────────────────────────────────────
#
# The genetics audit found no two-caller test of any DNA tool. The tools
# scope their own SQL by caller id; this is the proof through the transport.

def test_two_callers_read_two_genomes():
    _seed_dna()
    _clear_caller()
    his = _payload(_call("lookup_variants", {"mode": "high_magnitude", "min_magnitude": 3.0}, ALICE))
    hers = _payload(_call("lookup_variants", {"mode": "high_magnitude", "min_magnitude": 3.0}, BOB))

    assert sorted(v["rsid"] for v in his) == ["rs1", "rs2"]
    assert [v["rsid"] for v in hers] == ["rs1"]
    # Each sees the genotype page bound to their own letters, not the other's.
    his_rs1 = next(v for v in his if v["rsid"] == "rs1")
    assert his_rs1["genotype"] == "AG" and his_rs1["summary"] == "his page"
    assert his_rs1["magnitude"] == 4.5 and his_rs1["strand"] == "forward"
    assert hers[0]["genotype"] == "TT" and hers[0]["summary"] == "her page"
    assert "his page" not in json.dumps(hers)
    assert "her page" not in json.dumps(his)


def test_query_variant_reports_the_allele_carried_not_the_rsid():
    """Audit H14: ClinVar was joined on rsID alone, so at a site with two
    alleles one row came back for whichever sorted first, and review stars
    were never shown."""
    _seed_dna()
    _clear_caller()
    his = _payload(_call("lookup_variants", {"mode": "rsid", "rsid": "rs1"}, ALICE))
    hers = _payload(_call("lookup_variants", {"mode": "rsid", "rsid": "rs1"}, BOB))

    assert his["genotype"] == "0/1" and hers["genotype"] == "1/1"
    assert [c["clinical_significance"] for c in his["clinvar"]] == ["Benign"]
    assert [c["clinical_significance"] for c in hers["clinvar"]] == ["Pathogenic"]
    assert his["clinvar"][0]["review_stars"] == 2
    assert his["clinvar"][0]["review_status"].startswith("criteria provided")
    assert hers["clinvar"][0]["last_evaluated"] == "2025-06-01"
    assert hers["clinvar"][0]["review_stars"] == 3


def test_trait_associations_are_carried_only_unless_asked():
    _seed_dna()
    _clear_caller()
    carried = _payload(_call("lookup_variants", {"mode": "traits"}, ALICE))
    # The list opens with its totals (HUD-324); the readings follow.
    assert carried[0]["type"] == "summary" and carried[0]["total"] == len(carried) - 1, carried[0]
    carried = carried[1:]
    by_trait = {r["mapped_trait"]: r for r in carried}
    # One copy of the coffee allele; the ambiguous height site is kept and
    # labeled; the zero-copy eye-color row is out.
    assert set(by_trait) == {"coffee consumption", "body height"}, by_trait
    coffee = by_trait["coffee consumption"]
    assert coffee["effect_allele_dosage"] == 1 and coffee["dosage_basis"] == "observed"
    assert coffee["effect_allele"] == "T" and coffee["other_allele"] == "C"
    assert coffee["effect"] == "OR 1.20 [1.1-1.3] (Cornelis 2015)"
    assert coffee["evidence_tier"] == "T2", "typed OR with interval from 91k: T2"
    assert "or_beta" not in coffee, "the untyped number is not handed out"
    height = by_trait["body height"]
    assert height["strand"] == "ambiguous" and height["dosage_basis"] == "ambiguous"
    assert height["effect_allele_dosage"] is None
    assert height["effect"] == "β=-0.02 SD [0.01-0.03] (Yengo 2018)", "a beta comes out signed, with its unit and interval"

    everything = _payload(_call("lookup_variants", {"mode": "traits", "carried_only": False}, ALICE))[1:]
    assert {r["mapped_trait"] for r in everything} == \
        {"coffee consumption", "eye color measurement", "body height"}
    eye = next(r for r in everything if r["mapped_trait"] == "eye color measurement")
    assert eye["effect_allele_dosage"] == 0 and eye["dosage_basis"] == "observed"
    assert eye["effect"] == "OR 2.00 (PMID 3)"
    assert eye["evidence_tier"] == "T3", "no interval, n=1,200: T3"

    # And none of it is hers.
    assert _payload(_call("lookup_variants", {"mode": "traits", "carried_only": False}, BOB)) == []


def test_insight_search_is_case_insensitive_and_scoped():
    _seed_dna()
    _clear_caller()
    his = _payload(_call("get_dna_insights", {"query": "CAFFEINE"}, ALICE))
    hers = _payload(_call("get_dna_insights", {"query": "caffeine"}, BOB))
    assert [r["verdict"] for r in his] == ["Fast metabolizer"]
    assert [r["verdict"] for r in hers] == ["Slow metabolizer"]


def test_database_stats_counts_only_the_callers_snpedia_sites():
    # snpedia_annotations is filled from the rsIDs people carry, so its
    # total is an aggregate over everyone's genomes (HUD-93). The stat is the
    # caller's own: the rows the SQL reader would let them see.
    conn = _seed_dna()
    conn.executescript(
        """
        CREATE TABLE blood_test_reports (id INTEGER PRIMARY KEY, user_id INTEGER);
        CREATE TABLE blood_test_results (id INTEGER PRIMARY KEY, report_id INTEGER,
            biomarker_name TEXT, flag TEXT);
        CREATE TABLE manual_workouts (id INTEGER PRIMARY KEY, user_id INTEGER, status TEXT);
        CREATE TABLE manual_sets (id INTEGER PRIMARY KEY, user_id INTEGER, exercise_name TEXT, workout_id INTEGER);
        CREATE TABLE oura_workouts (id INTEGER PRIMARY KEY, user_id INTEGER);
        CREATE TABLE family_medical_history (id INTEGER PRIMARY KEY, user_id INTEGER, relation TEXT, condition TEXT, age_of_onset INTEGER, notes TEXT);
        CREATE TABLE personal_medical_history (id INTEGER PRIMARY KEY, user_id INTEGER, condition TEXT, diagnosed_year INTEGER, status TEXT, treatment TEXT, notes TEXT);
        CREATE TABLE health_questionnaire (id INTEGER PRIMARY KEY, user_id INTEGER, question_key TEXT, answer TEXT, details TEXT);
        CREATE TABLE health_notes (id INTEGER PRIMARY KEY, user_id INTEGER, note_type TEXT, title TEXT, content TEXT, date TEXT, created_at TEXT);
        CREATE TABLE user_profile (user_id INTEGER PRIMARY KEY, date_of_birth TEXT, height_cm REAL, education TEXT);
        """
    )
    _clear_caller()
    his = _payload(_call("get_health_briefing", {"include_stats": True}, ALICE))["database_stats"]
    hers = _payload(_call("get_health_briefing", {"include_stats": True}, BOB))["database_stats"]
    assert his["snpedia_annotations"] == 2, his
    assert hers["snpedia_annotations"] == 1, hers
    # Someone else's genome adds SNPedia sites: her number does not move.
    conn.executescript(
        """
        INSERT INTO variants VALUES (4, 1, 'alice@example.com', 'rs3', 'chr3', 300, 'G', 'A', '0/1', 'heterozygous', 30);
        INSERT INTO snpedia_annotations VALUES ('rs3', 2.0, 'good', 'his new site');
        """
    )
    after = _payload(_call("get_health_briefing", {"include_stats": True}, BOB))["database_stats"]
    assert after["snpedia_annotations"] == 1, after
    assert _payload(_call("get_health_briefing", {"include_stats": True}, ALICE))["database_stats"]["snpedia_annotations"] == 3


def test_dispatch_without_a_caller_is_a_programming_error():
    """`handle_request` takes the caller as a required argument so that a
    transport which forgets fails loudly here, rather than quietly answering
    as somebody."""
    _seed()
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "get_nutrition", "arguments": {"view": "log"}}}
    try:
        asyncio.run(handle_request(body))
    except TypeError:
        pass
    else:
        raise AssertionError("handle_request dispatched with no caller")


def _run():
    tests = [v for k, v in sorted(globals().items())
             if k.startswith("test_") and callable(v)]
    failed = 0
    for t in tests:
        try:
            t()
            print(f"  ok   {t.__name__}")
        except Exception as e:
            failed += 1
            print(f"  FAIL {t.__name__}: {type(e).__name__}: {e}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
