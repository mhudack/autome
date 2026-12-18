#!/usr/bin/env python3
"""Activation, onboarding and funnel events (HUD-20/22/24).

Pins:
  * every MCP tool is either mapped to a source or explicitly not counted —
    a new tool can't silently fall outside activation;
  * emptiness: an empty or "nothing found" result reads nothing;
  * answer grouping: per-run token, operator bucket, session + 120s gap;
  * activation fires once, at two distinct sources;
  * an empty counted read returns the no-data line; writes record nothing;
  * suggested questions follow the person's sources;
  * onboarding prefill from the waitlist;
  * every funnel.track call passes only allowlisted properties.
"""

import contextlib
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
os.environ.setdefault("DATABASE_URL", "postgresql://test@127.0.0.1:1/test")

from backend.services import activation as A, funnel as F  # noqa: E402

failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


class FakeConn:
    def __init__(self, answers=None):
        self.sql: list[tuple[str, tuple]] = []
        self.answers = list(answers or [])

    def execute(self, sql, params=()):
        self.sql.append((" ".join(sql.split()), tuple(params or ())))
        answer = self.answers.pop(0) if self.answers else None

        class R:
            def fetchone(_):
                return answer[0] if isinstance(answer, list) and answer else answer

            def fetchall(_):
                return answer if isinstance(answer, list) else ([] if answer is None else [answer])
        return R()

    def commit(self):
        pass

    def rollback(self):
        pass


def test_every_tool_is_mapped_or_excluded():
    from backend.routers.mcp import TOOLS
    unmapped = sorted(t for t in TOOLS if t not in A.TOOL_SOURCES and t not in A.NOT_COUNTED)
    check("no MCP tool is unmapped", not unmapped, ", ".join(unmapped))
    stale = sorted(t for t in list(A.TOOL_SOURCES) + list(A.NOT_COUNTED) if t not in TOOLS)
    check("no mapping names a tool that doesn't exist", not stale, ", ".join(stale))
    both = sorted(set(A.TOOL_SOURCES) & set(A.NOT_COUNTED))
    check("no tool is both counted and not", not both, ", ".join(both))
    check("every source has a label", all(c in A.SOURCE_LABELS for c in set(A.TOOL_SOURCES.values())))


def test_emptiness():
    check("[] is empty", A.is_empty([]))
    check("{} is empty", A.is_empty({}))
    check("empty JSON string is empty", A.is_empty("[]"))
    check("'No data found' is empty", A.is_empty("No data found for that period"))
    check("only meta keys and empty lists is empty", A.is_empty({"days": 30, "results": [], "count": 0}))
    check("a row is not empty", not A.is_empty([{"day": "2026-10-01", "score": 80}]))
    check("a non-zero figure is not empty", not A.is_empty({"average_score": 81}))
    check("an error is not 'empty' (it isn't counted either)", not A.is_empty({"error": "boom"}))


def test_sql_categories():
    check("oura + food", A.sql_sources("SELECT * FROM oura_daily_sleep s JOIN food_log f ON f.log_date = s.day")
          == ["oura", "food"])
    check("blood pressure before withings",
          A.sql_sources("select * from withings_blood_pressure") == ["blood_pressure"])
    check("unknown tables count nothing", A.sql_sources("SELECT 1 FROM pg_tables") == [])
    check("run_sql_query uses its tables", A.categories_for("run_sql_query", {"query": "SELECT * FROM variants"}) == ["genome"])
    check("a write tool has no category", A.categories_for("log_food", {}) == [])


def test_answer_grouping():
    saved = A._is_operator
    try:
        A._is_operator = lambda uid: False
        key, tag = A.answer_key_for(FakeConn(), 7, jti="abc", client="in_app", session_id="s1")
        check("in-app run is keyed by its token", key == "run:abc" and tag is None)

        conn = FakeConn([[{"answer_key": "s:s1:100"}]])
        key, tag = A.answer_key_for(conn, 7, jti=None, client="claude", session_id="s1", now=150)
        check("a call within 120s joins the open answer", key == "s:s1:100" and tag == "s:s1")
        check("the gap is 120s", conn.sql[0][1][2] == A.ANSWER_GAP_S)

        key, tag = A.answer_key_for(FakeConn([None]), 7, jti=None, client="claude", session_id="s1", now=999)
        check("after a gap a new answer starts", key == "s:s1:999")
        key, tag = A.answer_key_for(FakeConn([None]), 7, jti=None, client="other", session_id=None, now=5)
        check("no session id: per person", key == "u:7:5" and tag == "u:7")

        A._is_operator = lambda uid: True
        key, _ = A.answer_key_for(FakeConn(), 1, jti=None, client="other", session_id=None, now=601)
        check("operator session: 5-minute bucket", key == "op:1:2")
    finally:
        A._is_operator = saved


def test_activation_once():
    conn = FakeConn([[{"category": "oura"}], None])
    check("one source doesn't activate", A._activate(conn, 7, "k", "claude") is None)
    conn = FakeConn([[{"category": "oura"}, {"category": "food"}], {"id": 7}])
    got = A._activate(conn, 7, "k", "claude")
    check("two sources activate", got == ["food", "oura"], str(got))
    check("set only when not already set", "activated_at IS NULL" in conn.sql[1][0])
    conn = FakeConn([[{"category": "oura"}, {"category": "food"}], None])
    check("already activated: no second activation", A._activate(conn, 7, "k", "claude") is None)


@contextlib.contextmanager
def no_side_effects():
    saved = (F.note_active, F.food_logged, A.get_db_context)
    calls = []
    F.note_active = lambda uid, kind: calls.append(("active", kind))
    F.food_logged = lambda uid, method: calls.append(("food", method))

    @contextlib.contextmanager
    def boom():
        raise AssertionError("database touched")
        yield  # pragma: no cover
    A.get_db_context = boom
    try:
        yield calls
    finally:
        F.note_active, F.food_logged, A.get_db_context = saved


def test_record_call_paths():
    with no_side_effects() as calls:
        saved_has = A.has_any
        A.has_any = lambda uid, cat: False
        try:
            msg = A.record_call(7, "get_labs", {"view": "results"}, [])
        finally:
            A.has_any = saved_has
        check("empty labs read, no labs at all → the upload line",
              msg == A.NO_DATA["labs"].format(base=A._public_base()))
        check("an empty SQL result gets no line",
              A.record_call(7, "query_sql", {"action": "query", "sql": "SELECT * FROM food_log"}, []) is None)
        check("a meta tool returns nothing", A.record_call(7, "get_health_briefing", {}, {"x": 1}) is None)
        A.record_call(7, "log_food", {}, {"id": 3})
        check("log_food counts as the first food log path", ("food", "ai") in calls)
        check("an error result records nothing", A.record_call(7, "get_biometrics", {"metric": "sleep"}, {"error": "x"}) is None)
    for cat, line in A.NO_DATA.items():
        # Links follow the deployment's own address (staging → staging).
        check(f"no-data line for {cat} links to the app",
              "{base}/" in line and A._public_base() + "/" in line.format(base=A._public_base()))


class PeopleDB:
    """A database of who has rows in which tables, answering only the
    queries has_any makes, and refusing a query not scoped to the caller.
    `broken` names tables whose query raises, as a database error would."""

    def __init__(self, people: dict[int, set], broken: frozenset = frozenset()):
        self.people = people
        self.broken = broken
        self.sql: list[tuple[str, tuple]] = []

    def execute(self, sql, params=()):
        sql = " ".join(sql.split())
        params = tuple(params or ())
        self.sql.append((sql, params))
        if not params or len(set(params)) != 1:
            raise AssertionError(f"unscoped query: {sql} {params}")
        if not sql.startswith("SELECT EXISTS"):
            raise AssertionError(f"unexpected query: {sql}")
        tables = re.findall(r"FROM (\w+) WHERE user_id = %s", sql)
        if len(tables) != len(params):
            raise AssertionError(f"one user_id per table: {sql}")
        if self.broken & set(tables):
            raise RuntimeError("relation is broken")
        have = self.people.get(int(params[0]), set())
        answer = {"has": any(t in have for t in tables)}

        class R:
            def fetchone(_):
                return answer
        return R()

    def rollback(self):
        pass


@contextlib.contextmanager
def people(db: PeopleDB):
    saved = (F.note_active, A.get_db_context)
    F.note_active = lambda uid, kind: None
    A.get_db_context = contextlib.contextmanager(lambda: (yield db))
    try:
        yield db
    finally:
        F.note_active, A.get_db_context = saved


def _matched_nothing(msg) -> bool:
    return isinstance(msg, str) and "This person has" in msg and "other records" in msg


def test_empty_result_line_follows_what_the_person_has():
    # HUD-319: a person whose genome was imported and scored asked for one
    # score by trait, matched nothing, and was told "No genome yet. Upload…".
    no_genome = A.NO_DATA["genome"].format(base=A._public_base())
    no_labs = A.NO_DATA["labs"].format(base=A._public_base())
    no_oura = A.NO_DATA["oura"].format(base=A._public_base())
    db = PeopleDB({
        59: {"genome_sources", "variants", "blood_test_reports", "oura_daily_sleep"},
        60: set(),                                                   # nothing
        61: {"food_log"},                                            # food only
        62: {"variants"},                                            # a genome from before genome_sources
    })
    with people(db):
        msg = A.record_call(59, "get_genetic_risk", {"kind": "prs", "condition": "zzz", "panel": "screening"}, [])
        check("genome on record, filtered prs empty → not 'No genome yet'", msg != no_genome, msg)
        check("…it says the genome is on record and how to list every score",
              msg == A.MATCHED_NOTHING_BY_TOOL["get_genetic_risk:prs"] and "This person has a genome on record" in msg
              and "panel='all'" in msg and "no condition" in msg, msg)

        msg = A.record_call(59, "lookup_variants", {"mode": "search", "query": "x"}, "No results found for: x")
        check("genome on record, lookup_variants finds nothing → other records", _matched_nothing(msg), msg)

        msg = A.record_call(60, "get_genetic_risk", {"kind": "prs"}, [])
        check("no genome at all, prs empty → 'No genome yet'", msg == no_genome, msg)

        msg = A.record_call(59, "get_labs", {"view": "trend", "biomarker": "x"}, "No data found for biomarker: x")
        check("labs on record, one biomarker missing → other records, not the upload line",
              _matched_nothing(msg) and msg != no_labs, msg)
        msg = A.record_call(59, "get_labs", {"view": "results"},
                            {"message": "No blood test reports found"})
        check("labs on record, a JSON 'No … found' message → other records", _matched_nothing(msg), msg)
        msg = A.record_call(59, "get_biometrics", {"metric": "sleep", "date": "2026-10-01"}, "No sleep data for 2026-10-01")
        check("Oura on record, 'No sleep data for {day}' → other records", _matched_nothing(msg), msg)

        msg = A.record_call(61, "get_nutrition", {"view": "log", "date": "2026-10-01"}, [])
        check("food on record, an empty day → other records", _matched_nothing(msg) and "Log a meal" not in msg, msg)
        msg = A.record_call(61, "get_biometrics", {"metric": "sleep", "days": 7}, [])
        check("…and the same person with no Oura → the Oura line", msg == no_oura, msg)

        msg = A.record_call(62, "get_genetic_risk", {"kind": "prs", "condition": "zzz"}, [])
        check("a genome loaded before genome_sources still counts", msg == A.MATCHED_NOTHING_BY_TOOL["get_genetic_risk:prs"], msg)

        check("every query was scoped to the caller",
              all(p and all(x == p[0] for x in p) for _, p in db.sql) and
              {p[0] for _, p in db.sql} <= {59, 60, 61, 62})


def test_existence_check_only_on_empty():
    seen = []
    saved = (A.has_any, A.get_db_context, F.note_active)
    A.has_any = lambda uid, cat: seen.append((uid, cat)) or True
    A.get_db_context = contextlib.contextmanager(lambda: (yield FakeConn()))
    F.note_active = lambda uid, kind: None
    try:
        A.record_call(59, "get_genetic_risk", {"kind": "prs"}, {"n": 1, "scores": [{"pgs_id": "PGS000001", "percentile": 50}]})
        check("a result with data runs no existence check", seen == [], seen)
        check("an empty SQL result gets no line",
              A.record_call(59, "query_sql", {"action": "query", "sql": "SELECT * FROM prs_scores"}, []) is None)
        check("…and runs no existence check", seen == [], seen)
        A.record_call(59, "get_genetic_risk", {"kind": "prs"}, [])
        check("an empty read runs one, for its own category", seen == [(59, "genome")], seen)
    finally:
        A.has_any, A.get_db_context, F.note_active = saved


def test_failed_existence_check_says_nothing():
    @contextlib.contextmanager
    def down():
        raise RuntimeError("database unavailable")
        yield  # pragma: no cover
    saved = (A.get_db_context, F.note_active)
    A.get_db_context, F.note_active = down, (lambda uid, kind: None)
    try:
        check("no connection → no line (never a wrong 'you have none')",
              A.record_call(59, "get_genetic_risk", {"kind": "prs", "condition": "x"}, []) is None)
    finally:
        A.get_db_context, F.note_active = saved
    # Security review: primary_source swallowed errors and returned None,
    # which read as "no genome". The genome query raising must say nothing.
    for broken in ("genome_sources", "variants"):
        with people(PeopleDB({60: set()}, broken=frozenset({broken}))):
            check(f"the genome query failing on {broken} → no line",
                  A.record_call(60, "get_genetic_risk", {"kind": "prs"}, []) is None)


# Tables a category's tools read that don't define "has any" for it, each
# with its reason. Anything else a tool reads must be in HAS_ANY_TABLES.
NOT_HAS_ANY = {
    "manual_sets": "child rows of manual_workouts",
    "workout_videos": "child rows of manual_workouts",
    "strong_sets": "child rows of strong_workouts",
    "location_days": "place and weather context on a diary day, not journal data",
    "wiki_blocks": "part of a wiki page", "wiki_links": "part of a wiki page",
    "wiki_ai_notes": "AI notes on a wiki page",
    # Computed from the genome's variant rows: none exists without them.
    "user_allele_matches": "computed from the genome", "pharmcat_diplotypes": "computed from the genome",
    "pharmcat_recommendations": "computed from the genome", "user_ancestry": "computed from the genome",
    "dna_insights": "generated from the genome",
}

# The Apple Health tools read through services/apple_health; these are the
# functions they call and the tables those read (asserted below).
APPLE_HEALTH_READS = {
    "apple_daily": {"apple_health_daily_totals", "apple_health_samples", "apple_health_sleep_sessions"},
    "load_sleep_sessions": {"apple_health_sleep_sessions"},
    "load_heart_rate": {"apple_health_heart_rate_hourly"},
}


def _reads(src: str) -> set:
    return set(re.findall(r"\b(?:FROM|JOIN)\s+([a-z_][a-z0-9_]*)", src, re.I))


def _def(src: str, name: str) -> str:
    m = re.search(r"^def " + name + r"\(.*?(?=^@mcp\.tool|^def |\Z)", src, re.S | re.M)
    return m.group(0) if m else ""


def test_has_any_tables_cover_what_the_tools_read():
    src = open(os.path.join(ROOT, "mcp_server", "dna_server.py"), encoding="utf-8").read()
    owned = set(re.findall(r'"([a-z_0-9]+)"', src[src.index("_SQL_OWNED_TABLES = {"):src.index("_SQL_PARENT_OWNED")]))
    tables = {t for ts in A.HAS_ANY_TABLES.values() for t in ts}
    check("every has-any table is a per-person table", tables <= owned, sorted(tables - owned))
    missing = set(A.NO_DATA) - set(A.HAS_ANY_TABLES)
    check("every no-data category says what 'has any' means", not missing, sorted(missing))
    check("every matched-nothing line names a counted tool",
          all(t.split(":")[0] in A.TOOL_SOURCES for t in A.MATCHED_NOTHING_BY_TOOL))
    # Map each activation category to the underlying dna_server functions read by its v2 tools.
    cat_fns = {
        "oura": ["get_oura_summary", "get_oura_sleep", "get_oura_activity", "get_oura_readiness",
                 "get_oura_heart_rate", "get_oura_trends", "get_oura_daily", "get_oura_scores",
                 "compare_oura_periods", "get_oura_workouts", "get_oura_hrv", "get_oura_sleep_sessions",
                 "get_oura_stress", "get_oura_stress_trend", "get_oura_spo2", "get_oura_tags", "get_oura_calories",
                 "get_oura_workout_summary"],
        "withings": ["get_withings_summary", "get_withings_weight_trend", "get_withings_body_composition",
                     "get_withings_latest", "compare_withings_periods"],
        "apple_health": ["get_vitals_summary", "get_apple_health_daily", "get_apple_health_sleep",
                         "get_apple_health_heart_rate"],
        "blood_pressure": ["get_blood_pressure_summary", "get_blood_pressure_readings",
                           "get_blood_pressure_latest", "analyze_blood_pressure_trends"],
        "labs": ["get_blood_test_summary", "get_blood_test_results", "get_biomarker_trend",
                 "get_flagged_blood_results", "get_latest_blood_test", "list_biomarkers"],
        "food": ["get_food_log", "get_nutrition_summary", "analyze_nutrition_trends", "get_calorie_balance",
                 "get_recent_foods", "get_alcohol_log", "get_caffeine_log"],
        "workouts": ["get_workouts", "get_workout_summary", "get_workout_detail", "get_exercise_history", "get_workout_video"],
        "genome": ["query_variant", "search_variants", "get_pathogenic_variants", "get_drug_interactions",
                   "get_trait_associations", "get_high_magnitude_variants", "get_pgx_profile", "get_prs",
                   "get_apoe_status", "get_ancestry", "get_dna_insights", "search_dna_insights",
                   "get_absolute_risk", "get_site_call", "get_wgs_analyses", "get_prior_phenotype_status"],
        "mood": ["get_mood_summary", "get_mood_history"],
        "journal": ["get_diary_summary", "get_diary_entries", "get_wiki_page", "search_wiki",
                    "list_wiki_pages", "get_wiki_backlinks"],
        "supplements": ["get_supplements", "get_supplements_summary"],
    }
    for cat, listed in A.HAS_ANY_TABLES.items():
        gaps = []
        for tool in cat_fns[cat]:
            read = _reads(_def(src, tool)) & owned
            if cat == "apple_health":
                # get_vitals_summary also reads Oura and Withings; only this
                # category's own tables define it.
                read = {t for t in read if t.startswith("apple_health_")}
            extra = read - set(listed) - set(NOT_HAS_ANY)
            if extra:
                gaps.append(f"{tool}: {sorted(extra)}")
        check(f"{cat}: every table its tools read is listed", not gaps, "; ".join(gaps))
    ah = open(os.path.join(ROOT, "backend", "services", "apple_health.py"), encoding="utf-8").read()
    called = set()
    for tool in cat_fns["apple_health"]:
        called |= set(re.findall(r"\bah\.([a-z_]+)\(", _def(src, tool)))
    for fn in sorted(called - {"load_summary"}):
        got = {t for t in _reads(_def(ah, fn)) if t.startswith("apple_health_")}
        # A helper the tools call (day_range) reads no table.
        check(f"apple_health.{fn} reads what this test says", got == APPLE_HEALTH_READS.get(fn, set()), sorted(got))
    check("load_summary reads through apple_daily", "apple_daily" in _def(ah, "load_summary"))
    want = set().union(*APPLE_HEALTH_READS.values())
    check("apple_health lists every table its service functions read",
          want <= set(A.HAS_ANY_TABLES["apple_health"]), sorted(want - set(A.HAS_ANY_TABLES["apple_health"])))


def test_question_selection():
    from backend.routers.onboarding import select_questions, QUESTIONS
    check("15 templates", len(QUESTIONS) == 15)
    out = select_questions(["oura", "food", "workouts", "labs", "withings"])
    qs = out["questions"]
    check("five questions", len(qs) == 5)
    check("two-source questions first", all(len(set(q["sources"])) >= 2 for q in qs))
    from collections import Counter
    c = Counter(s for q in qs for s in q["sources"])
    check("no source in more than three", max(c.values()) <= 3, str(c))
    one = select_questions(["labs"])
    check("one source: single-source questions and connect_more", one["connect_more"]
          and [q["id"] for q in one["questions"]] == ["q13"])
    alt = select_questions(["blood_pressure", "food"])
    check("an 'any of' need resolves to what they have",
          any(q["id"] == "q12" and q["sources"] == ["blood_pressure", "food"] for q in alt["questions"]))
    check("nothing: no questions", select_questions([])["questions"] == [])


def test_onboarding_prefill_from_waitlist():
    from backend.routers import onboarding as O
    conn = FakeConn([
        {"email": "Ann@Example.com"},
        [{"email": "ann@work.example"}],
        {"tracks": '["oura", "bogus"]', "ai": "claude", "has_blood_test": True,
         "has_dna_file": False, "has_wgs": False},
    ])
    got = O._waitlist_answers(conn, 7)
    check("prefilled from the waitlist", got and got["tracks"] == ["oura"] and got["has_blood_test"] is True)
    check("looks up every address the person signs in with",
          conn.sql[2][1][0] == ["ann@example.com", "ann@work.example"])
    check("no waitlist row: no prefill", O._waitlist_answers(FakeConn([{"email": "x@y.z"}, [], None]), 7) is None)


def test_event_properties_are_allowlisted():
    try:
        F.check_props("activated", {"seconds_since_signup": 1, "weight_kg": 80})
        check("an unknown property is refused", False)
    except ValueError:
        check("an unknown property is refused", True)
    # Every funnel.track call site passes only allowed keyword properties.
    bad = []
    for dirpath, _, files in os.walk(os.path.join(ROOT, "backend")):
        for f in files:
            if not f.endswith(".py") or f.startswith("test_"):
                continue
            src = open(os.path.join(dirpath, f), encoding="utf-8").read()
            for m in re.finditer(r"funnel\.track\(([^()]*(?:\([^()]*\)[^()]*)*)\)", src, re.S):
                args = m.group(1)
                # The event is the second argument; a variable there (the
                # complete/skip helper) is checked by EVENT_PROPS at call time.
                ev = re.match(r'[^,]+,\s*"([a-z_]+)"', args)
                if not ev:
                    continue
                kws = set(re.findall(r"\b([a-z_]+)=", args)) - {"email"}
                extra = kws - F.EVENT_PROPS.get(ev.group(1), set())
                if ev.group(1) not in F.EVENT_PROPS or extra:
                    bad.append(f"{f}: {ev.group(1)} {sorted(extra)}")
    check("every call site's properties are allowlisted", not bad, "; ".join(bad))


def test_existing_accounts_never_need_onboarding():
    src = open(os.path.join(ROOT, "backend", "migrations", "m153_onboarding_activation.py"), encoding="utf-8").read()
    check("m153 gives every existing user a skipped legacy row",
          "INSERT INTO onboarding (user_id, skipped_at, current_step)" in src and "FROM users" in src)
    from backend.routers import onboarding as O
    import contextlib as _c
    saved = (O.get_db_context, O.available_sources, O.activation.activation_state)
    try:
        O.available_sources = lambda conn, uid: []
        O.activation.activation_state = lambda conn, uid: {"activated": False}
        def run(row):
            conn = FakeConn([row] if row is not None else [None, {"email": "n@x.com"}, [], None])
            O.get_db_context = _c.contextmanager(lambda: (yield conn))
            return O.get_onboarding(O.User("n@x.com", "", "", 9, "n@x.com"))
        base = {"tracks": "[]", "ai": None, "has_blood_test": False, "has_dna_file": False, "has_wgs": False,
                "prefilled": False, "answered_at": None, "current_step": None, "steps_done": "[]"}
        # HUD-294: no welcome screen, so nothing tells the client to go there.
        check("a skipped (legacy) account is not sent anywhere",
              "needs_onboarding" not in run({**base, "completed_at": None, "skipped_at": "2026-10-10"}))
        check("a brand-new account (no row) is not sent anywhere either",
              "needs_onboarding" not in run(None))
    finally:
        O.get_db_context, O.available_sources, O.activation.activation_state = saved


def test_food_logged_first_is_a_stored_marker():
    # HUD-56: "exactly one row" fired again after a deletion and not at all
    # for two racing first logs. A conditional UPDATE of a marker decides.
    import contextlib as _c
    saved = (F.get_db_context, F.track, F.note_active)
    sent = []
    try:
        F.track = lambda uid, event, **p: sent.append((uid, event, p))
        F.note_active = lambda uid, kind: None

        def run(answer):
            conn = FakeConn([None, answer])
            F.get_db_context = _c.contextmanager(lambda: (yield conn))
            sent.clear()
            F.food_logged(4, "text")
            return conn, list(sent)

        conn, out = run({"first": True})
        upd = conn.sql[1][0]
        check("first log: fires once, with the method", out == [(4, "food_logged_first", {"method": "text"})], out)
        check("the marker is set only if absent (one winner under the row lock)",
              upd.startswith("UPDATE onboarding SET steps_done = steps_done ||")
              and "NOT jsonb_exists(steps_done, %s)" in upd and conn.sql[1][1][2] == F.FOOD_FIRST_MARKER)
        check("a person with no onboarding row gets one first", conn.sql[0][0].startswith("INSERT INTO onboarding"))
        check("not by counting rows", "count(" not in upd)
        _, out = run(None)
        check("marker already set (a deletion, or the race's loser): nothing", out == [], out)
        _, out = run({"first": False})
        check("someone logging since before the marker: marked, nothing sent", out == [], out)
        check("the legacy test looks only at their own native rows older than the window",
              "f.user_id = %s" in upd and "'fulldna'" in upd and "make_interval(days => %s)" in upd)
        check("markers aren't counted as onboarding steps", F.FOOD_FIRST_MARKER in F.FIRST_MARKERS
              and not (F.FIRST_MARKERS & F.ONBOARDING_STEPS))
    finally:
        F.get_db_context, F.track, F.note_active = saved


def test_every_checklist_step_is_accepted():
    # The checklist marks each step done as it finishes (SetupChecklist.tsx).
    # food_goals, mood and diary were added there but not here, and every app
    # open got three 422s (HUD-317).
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    with open(os.path.join(root, "frontend", "src", "lib", "onboarding.ts")) as f:
        src = f.read()
    m = re.search(r"export type StepKey =(.*?)\n\n", src, re.S)
    check("StepKey found in onboarding.ts", m is not None)
    keys = set(re.findall(r"'([A-Za-z0-9_]+)'", m.group(1))) - {"track"}
    check("StepKey has the steps", len(keys) >= 10, sorted(keys))
    missing = keys - F.ONBOARDING_STEPS
    check("the server accepts every step the checklist marks done", not missing, sorted(missing))
    stale = F.ONBOARDING_STEPS - keys - {"connect"}
    check("the server lists no step the checklist doesn't have", not stale, sorted(stale))


def test_step_route_records_once_and_rejects_unknown():
    from fastapi import HTTPException
    from backend.routers import onboarding as O
    done = set()

    class Conn:
        def execute(self, sql, params=()):
            self.row = None
            if sql.startswith("UPDATE onboarding"):
                step = params[3]
                self.row = None if step in done else (1,)
                done.add(step)
            return self
        def fetchone(self):
            return self.row
        def commit(self):
            pass

    @contextlib.contextmanager
    def ctx():
        yield Conn()

    class User:
        user_id = 1

    saved = O.get_db_context, O.funnel.track
    O.get_db_context, O.funnel.track = ctx, lambda *a, **k: None
    try:
        for step in ("food_goals", "mood", "diary"):
            first = O.step_done(O.StepBody(step=step), User())
            again = O.step_done(O.StepBody(step=step), User())
            check(f"{step}: recorded once", first == {"ok": True, "new": True} and again["new"] is False,
                  (first, again))
        try:
            O.step_done(O.StepBody(step="not_a_step"), User())
            check("an unknown step is a 422", False)
        except HTTPException as e:
            check("an unknown step is a 422", e.status_code == 422, e.status_code)
    finally:
        O.get_db_context, O.funnel.track = saved


def test_onboarding_routes_require_auth():
    from backend.routers.onboarding import router
    from backend.auth.dependencies import require_auth
    for r in router.routes:
        deps = [d.call for d in r.dependant.dependencies]
        check(f"{sorted(r.methods)} {r.path} requires sign-in", require_auth in deps)


def _run():
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(f"\n{name}")
            try:
                fn()
            except Exception as e:
                failures.append(name)
                print(f"  FAIL {name}: {type(e).__name__}: {e}")
    print()
    if failures:
        print(f"\033[31m{len(failures)} failed\033[0m: {', '.join(failures)}")
        return 1
    print("\033[32mall passed\033[0m")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
