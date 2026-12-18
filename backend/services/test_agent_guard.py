#!/usr/bin/env python3
"""What an agent may write (HUD-240, security checklist A6 and the
prompt-injection section): services/agent_guard.py.

Pure: no database. `python backend/services/test_agent_guard.py`.
"""

import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path = [p for p in sys.path if os.path.abspath(p or ".") != _HERE]
sys.path.insert(0, os.path.dirname(os.path.dirname(_HERE)))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from backend.services import agent_guard as G  # noqa: E402

failures = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f"  {str(detail)[:300]}"))
    if not cond:
        failures.append(name)


def refused(fn, text, code=None):
    try:
        fn(text)
        return None
    except G.AgentWriteRefused as e:
        return e if (code is None or e.code == code) else None


def test_ordinary_work_notes_pass():
    for line in (
        "Merged PR #172: the parser files the new analyte under its own id. HUD-122",
        "Reviewed the upload flow; accept with fixes. Handoff to frontend-engineer, see [[Plan]]",
        "Deploy verified on /health, commit f90ed24, dirty false. HUD-238",
        "p95 dropped from 480 ms to 120 ms after the index; 3 steps left, 95% coverage",
        "Blocked on the lead: which migration range? See [[daniel/Migrations]]",
        "The alt text on the chart was missing; the last step now renders. 4G and 5G both fine.",
        "Ran ./scripts/test.sh: 221 passed, exit 0 [linear](https://linear.app/example/issue/HUD-240)",
        "if latency < budget we ship; R and D notes in [[Ideas]]",
    ):
        try:
            G.check_line(line)
            ok = True
        except G.AgentWriteRefused as e:
            ok, line = False, f"{line!r}: {e.code}"
        check(f"passes: {line[:60]}", ok, line)


def test_health_values_are_refused():
    for line in ("LDL came back at 3.2 mmol/L", "weight 75 kg this morning", "BP 128/82 mmHg",
                 "fasting result 5.4mmol/l", "ferritin 180 ng/mL", "took 500 mg twice", "had 3 drinks",
                 "resting 52 bpm", "ate 2400 kcal", "30 g protein at lunch", "2000 IU daily"):
        e = refused(G.check_line, line)
        check(f"refused: {line}", e is not None and e.code.startswith("health_"), e and e.code)


def test_health_names_are_refused():
    for line in ("Looked at his ferritin trend", "started metformin", "Mounjaro dose step",
                 "hemochromatosis screen", "type 2 diabetes risk card", "his vitamin D",
                 "my LDL review", "the patient's ApoB", "her recent HbA1c", "LDL came back high", "TSH was elevated",
                 "the ferritin is low", "diagnosed with asthma", "prescribed sertraline"):
        e = refused(G.check_line, line)
        check(f"refused: {line}", e is not None and e.code == "health_term", e and e.code)
    for line in ("the patient had a few beers and some alcohol", "she drank alcohol last night",
                 "he quit alcohol in March", "he takes a statin", "the patient is on an antibiotic",
                 "the patient took caffeine pills", "he is lactose intolerant"):
        e = refused(G.check_line, line)
        check(f"refused: {line}", e is not None and e.code == "health_term", e and e.code)
    for line in ("LDL, 190", "LDL (190)", "high LDL", "elevated ApoB", "ferritin low", "LDL: high", "LDL went up",
                 "the patient has high LDL", "he has low vitamin D", "the patient's LDL", "his ldl", "my apob",
                 "he is on statins", "she is on GLP-1", "the patient took antibiotics", "the patient's last few weekly LDL",
                 "the patient's most recent hs-CRP", "LDL was, as expected, high", "the ferritin result was very high"):
        e = refused(G.check_line, line)
        check(f"refused: {line}", e is not None and e.code.startswith("health_"), e and e.code)
    # Laundering through the topic-word allowance (HUD-244 security + QA review).
    for line in ("LDL-C 190", "LDL > 100", "LDL about 190", "LDL over 190", "LDL level 190", "LDL target 70",
                 "LDL went from 100 to 200", "LDL rose 20%", "LDL ninety", "ferritin four-hundred",
                 "protein goal 140", "protein target 140",
                 "LDL up from last week", "LDL went up", "LDL dropped", "LDL doubled", "ApoB improved",
                 "glucose spiked", "ferritin below range", "LDL (high)", "LDL came back normal",
                 "the patient drinks alcohol daily", "he takes statins", "patient 1's ferritin", "LDL for the patient",
                 "the user's LDL", "user 12 LDL trending up", "LDL for user 12", "his (recent) ferritin",
                 "he is a carrier", "homozygous carrier", "fat is 30"):
        e = refused(G.check_line, line)
        check(f"refused: {line!r}", e is not None and e.code.startswith("health_"), e and e.code)
    for line in ("Apo\u200bB 120", "L\u200bDL 190"):  # zero-width inside the name: refused by the health check too
        e = refused(G.check_health, line)
        check(f"check_health refuses: {line!r}", e is not None and e.code.startswith("health_"), e and e.code)
    for line in ("ferritin 412", "LDL: 3.2", "ApoB of 90", "alcohol 14", "TSH=2.1"):
        e = refused(G.check_line, line)
        check(f"refused: {line}", e is not None and e.code == "health_value", e and e.code)


def test_topic_words_pass_on_their_own():
    """HUD-244: a nutrient, biomarker or substance as a topic is not health data.
    Each line is what that role would write about its own domain."""
    for line in (
        # nutritionist
        "Fixed the protein goal cap so a blank row no longer zeroes it. HUD-117",
        "Reviewed the alcohol and caffeine log copy; accept with fixes, units now say drinks per day",
        "MyFitnessPal import maps fiber, sodium and sugar to the nutrition summary; reviewed, safe to ship",
        "Caffeine half-life note moved to the wiki; the half-life range is cited",
        # longevity physician
        "Reviewed the LDL and ApoB reference ranges on the labs page; wording is a flag, not a diagnosis",
        "HbA1c and TSH trend charts read correctly; accept with fixes on the units label",
        "The ferritin card needs a sex-specific range; handed to backend-engineer. HUD-122",
        "Sleep and HRV widgets reviewed; the vitamin D copy no longer says deficient",
        # geneticist
        "Reviewed the APOE gating wording and the PRS card; the pathogenic filter in the ClinVar import is correct",
        "Polygenic risk results now cite the ancestry caveat; carrier status copy unchanged",
        "Statins and GLP-1 interaction cards need the pharmacogenomics caveat; reviewed the PGx page",
        "High protein defaults reviewed; the ferritin reference range, not the value, is in the card",
        # personal trainer
        "Workout volume and VO2max trend cards reviewed; HRV is shown as a 7-day mean. HUD-210",
        "Body composition card now labels muscle and fat separately; accept with fixes",
    ):
        try:
            G.check_line(line)
            ok, detail = True, ""
        except G.AgentWriteRefused as e:
            ok, detail = False, e.code
        check(f"passes: {line[:70]}", ok, detail)
    check("strict (email) still refuses a bare topic word",
          refused(lambda x: G.check_health(x, strict=True), "the protein goal cap") is not None)
    check("a page about a topic passes",
          G.check_page("# Nutrition notes\n\nProtein, alcohol and LDL each get their own card.") is not None)


def test_genotypes_are_refused():
    for line in ("rs429358 (C;T) in the panel", "APOE e3/e4 shown", "he is ε4 positive",
                 "rs1801133 T/T", "homozygous for the variant", "he is heterozygous"):
        e = refused(G.check_line, line)
        check(f"refused: {line}", e is not None and e.code.startswith("health_"), e and e.code)


def test_security_review_bypasses_are_closed():
    """Each of these got through the first version (security review, HUD-240)."""
    for line in ("BP 140/90", "pressure was 128/82 this morning", "140/90 BP", "resting HR 48", "HRV 62",
                 "heart rate of 68", "body fat 20.5%", "20.5% body fat", "muscle 41%", "HFE C282Y",
                 "BRCA2 variant", "MTHFR mutation", "rs429358 is TT", "rs1801133 (C;T)", "c.1234A>G found",
                 "Lexapro", "on Zoloft now", "lowercase ldl 190", "tsh 2.1", "TSH=2.1",
                 "the \u0391poB 90 chart", "the \u0410poB 90 chart", "\uff2c\uff24\uff2c 190",
                 "his \u0391poB", "my \uff2c\uff24\uff2c", "\u0391poB 90"):
        e = refused(G.check_line, line)
        check(f"refused: {line!r}", e is not None and e.code.startswith("health_"), e and e.code)


def test_engineering_lines_still_pass():
    for line in ("Merged PR #172 for HUD-238", "m204 converts the column", "220 passed, 0 failed",
                 "Postgres on port 5432", "TTL 10 min for agent tokens", "HTTP 403 from the proxy",
                 "HTTP 401 on /api/mcp", "Added a dark variant of the button", "the API variant is gone",
                 "A6 and B4 done; C3 audit written", "e2e tests green, exit 0", "PR #176, m201-m204, 227 passed",
                 "Migration 203 heals 3 rows", "commit 018e177 on the branch"):
        try:
            G.check_line(line)
            ok, detail = True, ""
        except G.AgentWriteRefused as e:
            ok, detail = False, e.code
        check(f"passes: {line!r}", ok, detail)


def test_double_slash_is_refused():
    for line in ("[x]: //evil.example/path", "see //evil.example", "[ref][1] and [1]: //x.example",
                 "path \\\\evil.example\\share"):
        check(f"refused: {line!r}", refused(G.check_line, line, "link") is not None)
    check("an allowlisted https link keeps its //",
          G.check_line("done, [HUD-240](https://linear.app/example/issue/HUD-240)").startswith("done"))
    check("a page with a reference-style link to elsewhere is refused",
          refused(G.check_page, "# Notes\n\n[docs][1]\n\n[1]: //evil.example", "link") is not None)


def test_refusal_never_repeats_the_value():
    secret = "ferritin 412 ng/mL"
    e = refused(G.check_line, f"note: {secret}")
    check("refused", e is not None)
    check("the message names the rule, not the value",
          e is not None and "412" not in str(e) and "ferritin" not in str(e).lower() and "HUD-N" in str(e), str(e))


def test_shape():
    check("one line only", refused(G.check_line, "first\nsecond", "multiline") is not None)
    check("a unicode line separator counts", refused(G.check_line, "first second", "multiline") is not None)
    check("300 characters is the limit", G.check_line("a" * 300) == "a" * 300)
    check("301 is refused", refused(G.check_line, "a" * 301, "too_long") is not None)
    check("empty is refused", refused(G.check_line, "   ", "empty") is not None)
    check("bidi override refused", refused(G.check_line, "ok ‮ evil", "control") is not None)
    check("zero-width refused", refused(G.check_line, "o​k", "control") is not None)


def test_markup_and_links():
    check("raw HTML refused", refused(G.check_line, "hello <script>x</script>", "html") is not None)
    check("an img tag refused", refused(G.check_line, "<img src=x onerror=y>", "html") is not None)
    check("entities refused", refused(G.check_line, "&lt;script&gt;", "html") is not None)
    check("markdown image refused", refused(G.check_line, "![x](https://linear.app/a.png)", "image") is not None)
    check("an off-allowlist link refused",
          refused(G.check_line, "see [here](https://evil.example/x)", "link") is not None)
    check("a bare off-allowlist URL refused", refused(G.check_line, "see https://evil.example/x", "link") is not None)
    check("http refused", refused(G.check_line, "see http://linear.app/x", "link") is not None)
    check("javascript: refused", refused(G.check_line, "[x](javascript:alert(1))", "link") is not None)
    check("www. refused", refused(G.check_line, "see www.evil.example", "link") is not None)
    saved_gh = G.LINK_ALLOWLIST["github.com"]
    G.LINK_ALLOWLIST["github.com"] = "/example-org/"
    try:
        check("github outside example-org refused",
              refused(G.check_link, "https://github.com/someone/repo", "link") is not None)
        check("github.com/example-orgevil refused",
              refused(G.check_link, "https://github.com/example-orgevil/x", "link") is not None)
    finally:
        G.LINK_ALLOWLIST["github.com"] = saved_gh
    check("a credential in the URL refused",
          refused(G.check_link, "https://user:pw@linear.app/x", "link") is not None)
    check("a port refused", refused(G.check_link, "https://linear.app:8443/x", "link") is not None)
    check("a lookalike host refused", refused(G.check_link, "https://linear.app.evil.example/x", "link") is not None)
    for u in ("https://linear.app/example/issue/HUD-240", "https://github.com/example-org/FullDNA/pull/176",
              "https://example.com/wiki/agent/daniel/Plan"):
        check(f"allowed: {u}", G.check_link(u) == u)
    check("a link that carries a value refused",
          refused(G.check_link, "https://linear.app/x/ldl-3.2%20mmol%2FL", "health_value") is not None)


def test_entries_and_titles():
    e = G.format_entry("Merged. HUD-240", ["https://github.com/example-org/FullDNA/pull/177"])
    check("links are appended as markdown links",
          e == "Merged. HUD-240 [github.com/example-org/FullDNA/pull/177](https://github.com/example-org/FullDNA/pull/177)", e)
    check("at most 3 links", refused(lambda _: G.format_entry("x", ["https://linear.app/a"] * 4), "", "link"))
    check("a dated title is the diary's", refused(G.check_title, "2026-10-14", "title") is not None)
    check("a reserved title refused", refused(G.check_title, "__supp_notes__:1", "title") is not None)
    check("an ordinary title passes", G.check_title("Migrations plan") == "Migrations plan")
    check("a page with a health value refused", refused(G.check_page, "# Notes\n\nHis LDL is 4.1 mmol/L") is not None)
    check("a page may span lines", G.check_page("# Plan\n\n- step one\n- step two") == "# Plan\n\n- step one\n- step two")


def test_many_topic_words_are_fast():
    import time
    t0 = time.time()
    for text in ("alcohol " * 2400, "LDL " * 4000, "Alex " * 3000 + "alcohol"):
        refused(G.check_page, text)
    check("20,000 characters of topic words check in under 2 seconds", time.time() - t0 < 2, time.time() - t0)
    check("A1c 5.4 is refused", refused(G.check_line, "A1c 5.4") is not None)
    check("ApoB higher is refused", refused(G.check_line, "ApoB higher") is not None)


def _run():
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(f"\n{name}")
            fn()
    print()
    if failures:
        print(f"{len(failures)} failed: {', '.join(failures)}")
        return 1
    print("all passed")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
