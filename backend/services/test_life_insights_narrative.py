#!/usr/bin/env python3
"""HUD-528 / HUD-548: Daily Brief focus rotation, change detection, history, and multi-paragraph findings.

Hand-rolled, no pytest: `python backend/services/test_life_insights_narrative.py`.
All fixtures are strictly synthetic.
"""

import json
import os
import sys
import types

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path = [p for p in sys.path if os.path.abspath(p or ".") != _HERE]
ROOT = os.path.dirname(os.path.dirname(_HERE))
sys.path.insert(0, ROOT)
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
try:
    import sentry_sdk  # noqa: F401
except ImportError:  # pragma: no cover
    sys.modules["sentry_sdk"] = types.ModuleType("sentry_sdk")

from backend.services import claude_extract as CX  # noqa: E402
from backend.services import disclosure as DS  # noqa: E402
from backend.services import life_insights as LI  # noqa: E402

failures: list[str] = []


def check(name: str, cond: bool, detail="") -> None:
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {str(detail)[:300]}")
        failures.append(name)


DATA = {
    "orientation": {"today": "2026-12-06", "coverage": {"food_log": {"rows": 120}}},
    "record": {
        "nutrition": {"fiber_g_60d": 36, "prior_fiber_g": 24},
        "blood_tests": {"apob_mg_dl": 84},
    },
}


def _raw_insight(**over):
    base = {
        "domain": "cardiometabolic",
        "title": "apob-fiber-trend",
        "verdict": "ApoB dropped to 84 mg/dL alongside 36 g/day of fiber.",
        "confidence": "established",
        "body": (
            "Your November 14th panel recorded ApoB at 84 mg/dL.\n\n"
            "Over the same 60-day window, average daily fiber reached 36 g.\n\n"
            "Repeating the lipid panel in six months will confirm the baseline holds."
        ),
        "action": "Keep daily fiber above 35 g and retest ApoB in May.",
        "evidence": [
            {"domain": "blood_tests", "detail": "ApoB 84 mg/dL", "source": "record.blood_tests.apob_mg_dl"},
            {"domain": "food_log", "detail": "36 g fiber", "source": "record.nutrition.fiber_g_60d"},
        ],
        "data_refs": ["blood_tests", "food_log"],
    }
    base.update(over)
    return base


class HistoryConn:
    def __init__(self, current=None, history=None):
        self.current = current
        self.history = list(history or [])
        self.statements: list[tuple[str, list]] = []

    def execute(self, sql, params=None):
        self.statements.append((sql, list(params or [])))
        cur = self.current
        hist = self.history

        class R:
            def fetchone(self_inner):
                if "FROM life_narrative " in sql:
                    return cur
                return None

            def fetchall(self_inner):
                if "FROM life_narrative_history" in sql:
                    return hist
                if "FROM life_narrative " in sql:
                    return [cur] if cur else []
                return []

        return R()

    def commit(self):
        pass

    def rollback(self):
        pass

    def close(self):
        pass


def test_prompts_enforce_focus_and_multi_paragraph_findings():
    np = LI._NARRATIVE_PROMPT
    check("narrative prompt names the HUD-548 data keys",
          all(k in np for k in ("focus_findings", "other_findings", "changes_since_last",
                                "previous_narrative", "earlier_focus")))
    check("narrative prompt has the focus/change section and no meta-commentary",
          "FOCUS, CHANGE, AND CONTINUITY" in np
          and "open with what is new" in np
          and "never the opener" in np
          and "Never write meta-commentary" in np)
    check("narrative length is a placeholder, not a fixed 4-6 paragraphs",
          "{length_rule}" in np and "Four to six" not in np)
    check("change counts are citable figures",
          "in the findings or in \\\n`changes_since_last`" in np or
          "in the findings or in \n`changes_since_last`" in np or
          "`changes_since_last`; never invent" in np)
    wp = LI._WRITE_PROMPT
    p = LI._PROMPT
    check("write prompt asks for 2-3 short paragraphs separated by \\n\\n",
          "2–3 short" in wp and "\\n\\n" in wp and "rule 9b" in wp)
    check("base prompt body schema specifies 2-3 short paragraphs separated by \\n\\n",
          "2-3 short, readable paragraphs separated by \\n\\n" in p)


def _ins(domain, title):
    return {"domain": domain, "title": title}


def test_select_focus_rotates_domains():
    insights = [_ins("cardiometabolic", "a"), _ins("sleep-recovery", "b"),
                _ins("nutrition", "c"), _ins("data-gaps", "d")]
    got = LI.select_focus(insights, [], {})
    check("no history: the top finding leads alone on a quiet day",
          [i["title"] for i in got] == ["a"], got)

    recent = [{"written": "2026-12-05", "domains": ["cardiometabolic"]},
              {"written": "2026-12-04", "domains": ["sleep-recovery"]}]
    got = LI.select_focus(insights, recent, {})
    check("domains that led recently are skipped", [i["title"] for i in got] == ["c"], got)

    got = LI.select_focus(insights, recent, {"workouts": {"count": 3}, "diary_days": {"count": 2}})
    check("near-daily changes do not reopen a domain or add a second lead",
          [i["title"] for i in got] == ["c"], got)

    got = LI.select_focus(insights, recent, {"lab_reports": {"count": 1, "dates": ["2026-12-05"]}})
    check("a new lab report puts cardiometabolic first, with a second lead",
          [i["title"] for i in got] == ["a", "c"], got)

    low_labs = [_ins("mind", "m"), _ins("nutrition", "n"), _ins("cardiometabolic", "ldl")]
    got = LI.select_focus(low_labs, [], {"lab_reports": {"count": 1}})
    check("a reopened domain leads even when it ranks low", got[0]["title"] == "ldl", got)

    all_recent = [{"written": "3", "domains": ["nutrition"]},
                  {"written": "2", "domains": ["sleep-recovery"]},
                  {"written": "1", "domains": ["cardiometabolic"]}]
    got = LI.select_focus(insights, all_recent, {})
    check("every domain cooling: the one led longest ago wins",
          [i["title"] for i in got] == ["a"], got)

    got = LI.select_focus([_ins("data-gaps", "only")], [], {})
    check("data-gaps leads only when nothing else exists", [i["title"] for i in got] == ["only"], got)
    check("no insights: no focus", LI.select_focus([], [], {}) == [])

    dup = [_ins("nutrition", "n1"), _ins("nutrition", "n2"), _ins("mind", "m")]
    got = LI.select_focus(dup, [], {"mood_questionnaires": {"count": 1}})
    check("two leads come from different domains, reopened first",
          [i["title"] for i in got] == ["m", "n1"], got)

    led = [{"written": "1", "domains": ["nutrition"], "keys": [LI.life_insight_key("n1")]}]
    for age in range(3):
        led.insert(0, {"written": f"x{age}", "domains": ["mind"], "keys": []})
    got = LI.select_focus(dup, led, {})
    check("within a domain, the finding that led recently waits", [i["title"] for i in got] == ["n2"], got)


def test_rotation_over_quiet_week_covers_every_domain():
    """Nine quiet days, five domains, weigh-ins daily: every domain leads
    before any repeats, and nothing leads twice within the cooldown."""
    plan = [_ins("cardiometabolic", "ldl"), _ins("cardiometabolic", "apob"),
            _ins("body-training", "vo2"), _ins("sleep-recovery", "sleep"),
            _ins("nutrition", "fiber"), _ins("mind", "stress"), _ins("data-gaps", "gap")]
    history: list[dict] = []
    leads = []
    for _ in range(9):
        got = LI.select_focus(plan, history[:LI.NARRATIVE_FOCUS_HISTORY], {"weigh_ins": {"count": 1}})
        check("quiet day has exactly one lead", len(got) == 1, got)
        leads.append(got[0])
        rec = json.loads(LI.narrative_focus_record(got))
        history.insert(0, {"written": str(len(leads)), "domains": rec["domains"], "keys": rec["keys"]})
    domains = [l["domain"] for l in leads]
    check("the first five days cover five different domains", len(set(domains[:5])) == 5, domains)
    check("no domain leads twice within the cooldown",
          all(domains[i] not in domains[max(0, i - LI.NARRATIVE_FOCUS_COOLDOWN):i] for i in range(len(domains))),
          domains)
    titles = [l["title"] for l in leads if l["domain"] == "cardiometabolic"]
    check("a domain's second turn leads with a different finding",
          len(titles) >= 2 and titles[0] != titles[1], titles)
    check("data-gaps never leads", "data-gaps" not in domains, domains)


def test_length_rule_keys_on_discrete_events():
    check("routine logging is a quiet day",
          not LI.discrete_changes({"workouts": {"count": 2}, "weigh_ins": {"count": 1}, "diary_days": {"count": 1}}))
    check("a new lab report is an active day", LI.discrete_changes({"lab_reports": {"count": 1}}))


def test_last_time_on_skips_yesterday():
    recent = [{"written": "d3", "domains": ["mind"], "content": "yesterday"},
              {"written": "d2", "domains": ["nutrition"], "content": "two days ago"},
              {"written": "d1", "domains": ["mind"], "content": "three days ago"}]
    got = LI.last_time_on(recent, "mind")
    check("last time skips yesterday's brief and finds the earlier one",
          got and got["content"] == "three days ago", got)
    check("no earlier brief on the domain: none", LI.last_time_on(recent, "longevity") is None)


def test_focus_record_holds_only_slugs_and_keys():
    rec = json.loads(LI.narrative_focus_record(
        [_ins("cardiometabolic", "Your ApoB and fiber"), _ins("bogus", "x"),
         _ins("longevity", "Your APOE e4 status")]))
    check("focus record keeps only known domain slugs",
          rec["domains"] == ["cardiometabolic", "longevity"], rec)
    check("focus record keys are opaque hashes, none for an APOE title",
          len(rec["keys"]) == 2
          and all(LI.LIFE_INSIGHT_KEY_RE.match(k) for k in rec["keys"])
          and LI.life_insight_key("Your APOE e4 status") not in rec["keys"], rec)
    empty = {"domains": [], "keys": []}
    check("malformed stored focus reads as nothing",
          LI._parse_focus("not json") == empty and LI._parse_focus(None) == empty
          and LI._parse_focus('{"domains": ["mind", "nope", 3], "keys": ["evil text", "life:0123456789abcdef"]}')
          == {"domains": ["mind"], "keys": ["life:0123456789abcdef"]})


class ChangesConn:
    def __init__(self, tables):
        self.tables = tables
        self.statements = []

    def execute(self, sql, params=None):
        self.statements.append((sql, list(params or [])))
        rows = []
        for key, val in self.tables.items():
            if key in sql:
                if isinstance(val, Exception):
                    raise val
                rows = val

        class R:
            def fetchall(self_inner):
                return rows

            def fetchone(self_inner):
                return rows[0] if rows else None

        return R()


def test_build_changes_since_reports_counts_and_dates_only():
    conn = ChangesConn({
        "blood_test_reports": [{"d": "2026-12-04"}],
        "manual_workouts": [{"d": "2026-12-05"}, {"d": "2026-12-06"}],
        "withings_measurements": RuntimeError("no such table"),
        "wiki_pages": [],
    })
    got = LI.build_changes_since(conn, 7, "2026-12-05 04:00:00")
    check("lab report and workouts are reported with counts and dates",
          got.get("lab_reports") == {"count": 1, "dates": ["2026-12-04"]}
          and got.get("workouts") == {"count": 2, "dates": ["2026-12-05", "2026-12-06"]}, got)
    check("a missing table and empty results report nothing",
          "weigh_ins" not in got and "diary_days" not in got and "imaging_studies" not in got, got)
    check("every probe is scoped to the user",
          all(params and params[0] == 7 for _, params in conn.statements), conn.statements)
    check("the timestamp cutoff is the previous brief's time",
          any(params[1:] == ["2026-12-05 04:00:00"] for _, params in conn.statements))
    got2 = LI.build_changes_since(ChangesConn({}), 7, None)
    check("no previous brief: nothing found is an empty dict", got2 == {}, got2)


def test_load_recent_focus_reads_current_and_history():
    conn = HistoryConn(
        current={"at": "2026-12-06 04:00:00", "content": "x", "focus": '{"domains": ["nutrition"]}'},
        history=[
            {"at": "2026-12-06 04:00:00", "content": "x", "focus": '{"domains": ["nutrition"]}'},
            {"at": "2026-12-05 04:00:00", "content": "y", "focus": '{"domains": ["mind"]}'},
            {"at": "2026-12-04 04:00:00", "content": "z", "focus": None},
            {"at": "2026-12-03 04:00:00", "content": "w", "focus": '{"domains": ["longevity"]}'},
        ],
    )
    recent, since = LI._load_recent_focus(conn, 7)
    check("since is the current brief's timestamp", since == "2026-12-06 04:00:00", since)
    check("newest first, deduplicated, with text for last-time lookups",
          [r["domains"] for r in recent] == [["nutrition"], ["mind"], [], ["longevity"]]
          and [r["content"] for r in recent] == ["x", "y", "z", "w"], recent)
    empty, since2 = LI._load_recent_focus(HistoryConn(), 7)
    check("no briefs yet: no focus and no since", empty == [] and since2 is None)


def test_clean_insight_preserves_and_normalizes_paragraphs():
    out = LI._clean_insight(_raw_insight(), DATA)
    check("3-paragraph body survives intact",
          out is not None and out["body"].count("\n\n") == 2, out)

    messy = "First paragraph   with spaces.\r\nSecond paragraph.\n\n\n  Third\tparagraph.  \r\n"
    out2 = LI._clean_insight(_raw_insight(body=messy), DATA)
    expected = "First paragraph with spaces.\n\nSecond paragraph.\n\nThird paragraph."
    check("single/CRLF/excessive newlines normalize cleanly to \\n\\n",
          out2 is not None and out2["body"] == expected, out2 and out2["body"])

    single = "Last home BP reading was 116/74 mmHg 42 days ago."
    out3 = LI._clean_insight(_raw_insight(body=single), DATA)
    check("single-paragraph reminder stays a single paragraph",
          out3 is not None and out3["body"] == single, out3 and out3["body"])

    check("whitespace/newline-only body is rejected",
          LI._clean_insight(_raw_insight(body="  \n\n  \r\n "), DATA) is None)
    check("over-4000-char body is still rejected",
          LI._clean_insight(_raw_insight(body=("x" * 2000) + "\n\n" + ("y" * 2001)), DATA) is None)


def test_load_recent_narratives_dedupes_bounds_and_handles_empty():
    empty_conn = HistoryConn(current=None, history=[])
    check("empty tables return empty list without error",
          LI._load_recent_narratives(empty_conn, 7, apoe_value="hide") == [])

    hist_only = HistoryConn(
        current=None,
        history=[
            {"at": "2026-12-05 06:00:00", "content": "Yesterday's [ApoB](/blood?biomarker=ApoB) note."},
            {"at": "2026-12-04 06:00:00", "content": "Two days ago sleep trend."},
        ],
    )
    got_hist = LI._load_recent_narratives(hist_only, 7, apoe_value="hide")
    check("falls back to history when current life_narrative is empty",
          len(got_hist) == 2 and got_hist[0]["written"] == "2026-12-05 06:00", got_hist)
    check("strips inline markdown links from prior narratives",
          got_hist[0]["content"] == "Yesterday's ApoB note.", got_hist[0])

    # Current + 5 history rows including a duplicate of current and an oversized entry
    long_text = " ".join(["word"] * 500)  # 2499 chars
    full_conn = HistoryConn(
        current={"at": "2026-12-05 07:00:00", "content": "Day 5 narrative focus on VO2 max."},
        history=[
            {"at": "2026-12-05 07:00:00", "content": "Day 5 narrative focus on VO2 max."},  # duplicate
            {"at": "2026-12-04 07:00:00", "content": long_text},
            {"at": "2026-12-03 07:00:00", "content": "Day 3 narrative focus on fiber."},
            {"at": "2026-12-02 07:00:00", "content": "Day 2 narrative focus on bedtime."},
            {"at": "2026-12-01 07:00:00", "content": "Day 1 narrative should be beyond limit."},
        ],
    )
    got = LI._load_recent_narratives(full_conn, 7, apoe_value="hide")
    check("deduplicates current row and caps at RECENT_NARRATIVE_LIMIT",
          len(got) == LI.RECENT_NARRATIVE_LIMIT
          and [g["written"] for g in got] == ["2026-12-05 07:00", "2026-12-04 07:00", "2026-12-03 07:00", "2026-12-02 07:00"],
          got)
    check("oversized prior narrative is bounded cleanly with ellipsis",
          len(got[1]["content"]) <= LI.RECENT_NARRATIVE_MAX_CHARS + 1
          and got[1]["content"].endswith("…")
          and not got[1]["content"].endswith("wor…"),
          (len(got[1]["content"]), got[1]["content"][-12:]))
    check("total excerpt characters stay within budget",
          sum(len(g["content"]) for g in got) <= LI.RECENT_NARRATIVE_TOTAL_CHARS + LI.RECENT_NARRATIVE_LIMIT)


def test_load_recent_narratives_respects_apoe_gate():
    conn = HistoryConn(
        current={"at": "2026-12-05 07:00:00", "content": "Your APOE e4 status shapes lipid targets."},
        history=[
            {"at": "2026-12-04 07:00:00", "content": "Safe sleep regularity observation."},
            {"at": "2026-12-03 07:00:00", "content": "Mention of rs429358 variant."},
            {"at": "2026-12-02 07:00:00", "content": "Safe Zone 2 cycling observation."},
        ],
    )
    hidden = LI._load_recent_narratives(conn, 7, apoe_value="hide")
    check("APOE-mentioning prior narratives are excluded when hidden",
          len(hidden) == 2
          and all("APOE" not in g["content"] and "rs429358" not in g["content"] for g in hidden),
          hidden)
    shown = LI._load_recent_narratives(conn, 7, apoe_value="show")
    check("APOE-mentioning prior narratives are kept when shown",
          len(shown) == 4 and "APOE" in shown[0]["content"], shown)


def test_generate_passes_focus_changes_and_previous_narrative():
    import backend.database as DB

    calls: list[dict] = []
    replies = [
        json.dumps([{"title": "apob-fiber-trend", "domain": "cardiometabolic", "why": "84 mg/dL"}]),
        json.dumps([_raw_insight()]),
        "Aerobic fitness climbed steadily over the last 30 days. " * 8,
    ]

    async def fake_extract(prompt, data, **kw):
        calls.append({"prompt": prompt, "data": data, **kw})
        return replies.pop(0)

    conn = HistoryConn(
        current={"at": "2026-12-05 07:00:00", "content": "Day 5 focus on sleep regularity.",
                 "focus": '{"domains": ["sleep-recovery"]}'},
        history=[
            {"at": "2026-12-04 07:00:00", "content": "Day 4 focus on training volume.",
             "focus": '{"domains": ["body-training"]}'},
            {"at": "2026-12-03 07:00:00", "content": "Day 3 focus on iron markers.", "focus": None},
        ],
    )
    saved = (
        CX.extract_text, DB.get_db_connection, LI.build_orientation, LI.build_context,
        LI._set_run, LI._touch_run, LI._clear_cancel, LI._stop_if_cancelled, DS.apoe_disclosure,
    )
    runs = []
    try:
        CX.extract_text = fake_extract
        DB.get_db_connection = lambda: conn
        LI.build_orientation = lambda c, u, apoe_value=None: DATA["orientation"]
        LI.build_context = lambda c, u, apoe_value=None: DATA["record"]
        LI._set_run = lambda u, **f: runs.append(f)
        LI._touch_run = lambda u: None
        LI._clear_cancel = lambda u: None
        LI._stop_if_cancelled = lambda u: None
        DS.apoe_disclosure = lambda c, u: "hide"
        LI._generate(7)
    finally:
        (
            CX.extract_text, DB.get_db_connection, LI.build_orientation, LI.build_context,
            LI._set_run, LI._touch_run, LI._clear_cancel, LI._stop_if_cancelled, DS.apoe_disclosure,
        ) = saved

    check("three extract calls ran", len(calls) == 3, len(calls))
    narr_payload = json.loads(calls[2]["data"]) if len(calls) == 3 else {}
    check("Pass 3 receives the full previous narrative and earlier focus domains",
          narr_payload.get("previous_narrative", {}).get("written") == "2026-12-05 07:00"
          and narr_payload["previous_narrative"]["content"] == "Day 5 focus on sleep regularity."
          and "earlier_narratives" not in narr_payload
          and [f["domains"] for f in narr_payload.get("earlier_focus") or []]
              == [["sleep-recovery"], ["body-training"], []]
          and all(set(f) == {"written", "domains"} for f in narr_payload["earlier_focus"]),
          narr_payload)
    check("Pass 3 receives a focus finding, the other findings, and changes",
          [f["title"] for f in narr_payload.get("focus_findings") or []] == ["apob-fiber-trend"]
          and narr_payload.get("other_findings") == []
          and narr_payload.get("changes_since_last") == {},
          narr_payload)
    check("quiet day: the prompt asks for the short length",
          LI.QUIET_LENGTH_RULE in calls[2]["prompt"] and "{length_rule}" not in calls[2]["prompt"])
    stored = [p for sql, p in conn.statements if "INSERT INTO life_narrative (" in sql]
    check("the brief's focus is stored with it",
          stored and json.loads(stored[0][2])["domains"] == ["cardiometabolic"], stored)
    check("history keeps the replaced brief's focus",
          any("INSERT INTO life_narrative_history (user_id, content, generated_at, focus)" in sql
              for sql, _ in conn.statements))
    check("prior narrative text never leaks into system/user prompt",
          "Day 5 focus" not in calls[2]["prompt"] and "Day 4 focus" not in calls[2]["prompt"])
    check("run completed cleanly", runs and runs[-1].get("status") == "complete", runs[-1:])


def _run():
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(name)
            fn()
    if failures:
        print(f"{len(failures)} failed")
        sys.exit(1)
    print("all passed")


if __name__ == "__main__":
    _run()
