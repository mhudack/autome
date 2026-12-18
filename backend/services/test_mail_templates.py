#!/usr/bin/env python3
"""Email templates and where the tables sit (HUD-55).

`python backend/services/test_mail_templates.py`.

* Every kind renders in HTML and plain text, and the preview route is
  operators-only.
* No health data, ever (CLAUDE.md, "Email"): no template variable and no
  allowed context key may be named like a health field. The structural guard
  is in the kinds (a caller can pass only the keys listed); this is the
  tripwire on the names.
* Nothing loads remotely and nothing tracks: no <img>, no external
  stylesheet or script, links only to our own origin.
* The four tables are refused by the SQL tool (rows with no user_id must
  never reach an ordinary user).
"""

import inspect
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
os.environ.pop("FRONTEND_URL", None)
os.environ.pop("EMAIL_SITE_URL", None)

from backend.services.mail import kinds as K  # noqa: E402
from backend.services.mail import render as R  # noqa: E402
from backend.testing.fake_mail_db import template_variables  # noqa: E402

failures: list[str] = []

# Names that would mean a template is carrying health data. Substring match
# on the lowercased variable name.
FORBIDDEN = ("biomarker", "genotype", "genome", "variant", "condition", "medication", "drug",
             "diagnos", "value", "result", "lab", "test", "score", "risk", "sleep", "weight",
             "glucose", "heart", "blood", "symptom", "substance", "finding", "insight", "dose",
             "alcohol", "caffeine", "calorie", "food", "mood", "apoe", "snp", "rsid", "track",
             "survey", "has_")
ALLOWED_VARS = {"site_url", "site_host", "sign_in_url", "subject", "body", "email",
                # Support (HUD-68): a request number, a user id, and one of
                # four fixed kind labels (Kind.values enforces all three).
                "request_id", "user_id", "kind_label",
                # HUD-320: the recipient's own unsubscribe link, built by
                # enqueue for a kind with a category (mail/unsubscribe.py).
                "unsubscribe_url"}
# Variables only one kind's templates may use. support_reply_thread (HUD-118)
# carries the reply and the earlier messages as text, only to a person who
# opted in; mail/thread.py escapes them (test_mail_thread.py pins it). No
# other template may name them.
# weekly_digest (HUD-43, rules in HUD-394): `facts`, the person's own numbers as
# fixed sentences built by services/weekly_digest.blocks from a list of metric
# ids and plain numbers; check_facts refuses anything else.
KIND_ONLY_VARS = {"support_reply_thread": {"reply", "thread"},
                  "weekly_digest": {"facts", "period"}}
# The kinds that may carry caller-supplied text or the person's own data in
# the body, and so have `blocks` and a send-time check. Exactly these two; a
# third needs its own review and a new line here.
EXEMPT_KINDS = {"support_reply_thread", "weekly_digest"}
# Words that mean health data in a rendered body. No kind outside EXEMPT_KINDS
# may render any of them from its sample.
BODY_HEALTH_WORDS = ("sleep", "hrv", "heart", "steps", "alcohol", "caffeine", "calorie", "weigh-in",
                     "workout", "genotype", "apoe", "biomarker", "medication", "condition")
# Exact names a FORBIDDEN substring hits by accident. `kind_label` holds
# "label", not a lab; its value is restricted to the four support kind
# labels by mail/kinds.py, so it can carry nothing else.
NOT_HEALTH = {"kind_label"}
# Links a template may carry: our own origin, or a path on it built only
# from the allowed variables.
OWN_LINKS = {"${site_url}", "${sign_in_url}", "${site_url}/dna", "${site_url}/support/${request_id}",
             "${site_url}/operator/support/${request_id}",
             # HUD-320: the gratitude prompt, and a reminder's unsubscribe link.
             "${site_url}/gratitude", "${unsubscribe_url}"}


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


def _all_template_files():
    return sorted(p for p in R.TEMPLATE_DIR.iterdir() if p.is_file())


def test_every_kind_renders_both_formats():
    for name, k in K.KINDS.items():
        r = R.render(name, k.sample)
        check(f"{name}: subject is one line", r.subject and "\n" not in r.subject, repr(r.subject))
        check(f"{name}: HTML is a document", r.html.lstrip().startswith("<!doctype html>") and "</html>" in r.html)
        check(f"{name}: text part has content and no markup", len(r.text) > 40 and "<" not in r.text)
        check(f"{name}: no unfilled variables", "$" not in r.text and "${" not in r.html)
        urls = re.findall(r"https?://\S+", r.text)
        check(f"{name}: any link is to our own site",
              all(u.startswith("https://example.com") for u in urls), str(urls))
        for f in R.template_names(name):
            check(f"{name}: has {f}", (R.TEMPLATE_DIR / f).is_file())


def test_exact_copy():
    """The product manager's wording (HUD-55 review), word for word."""
    a = R.render("waitlist_approved", {"email": "ann@example.com"})
    check("you're-in subject", a.subject == "You can now sign in to Autome", a.subject)
    check("you're-in text", a.text.startswith(
        "You're in.\n\nSign in with Google as ann@example.com:\nhttps://example.com/login\n\n"
        "Questions? Reply to this email.\n"), repr(a.text))
    check("you're-in HTML", "<p style=\"margin:0 0 16px 0;\">You're in.</p>" in a.html
          and "Sign in with Google as ann@example.com.</p>" in a.html and ">Sign in</a>" in a.html
          and "Questions? Reply to this email.</p>" in a.html)
    c = R.render("waitlist_confirmation")
    check("confirmation subject", c.subject == "You're on the Autome waitlist")
    check("confirmation text", c.text.startswith(
        "You're on the Autome waitlist.\n\nWe'll email this address when there's a place for you.\n\n"
        "To leave the waitlist or ask a question, reply to this email.\n"), repr(c.text))
    check("confirmation has no site link", "https://" not in c.text and "<a " not in c.html)
    try:
        R.render("waitlist_approved")
        check("you're-in without the address refuses to render", False)
    except KeyError:
        check("you're-in without the address refuses to render", True)


def test_html_escapes_values():
    saved = R.base_context
    R.base_context = lambda: {"site_url": 'https://x.test/"><script>', "site_host": "<b>",
                              "sign_in_url": "https://x.test/login"}
    try:
        r = R.render("waitlist_approved", {"email": "x<i>@example.com"})
    finally:
        R.base_context = saved
    check("values are HTML-escaped in the HTML part",
          "<script>" not in r.html and "&lt;b&gt;" in r.html and "x&lt;i&gt;@example.com" in r.html)


def test_site_url_is_ours():
    saved = os.environ.get("FRONTEND_URL")
    try:
        os.environ["FRONTEND_URL"] = "http://localhost:5173"
        check("a non-https FRONTEND_URL falls back to the public site", R.site_url() == R.DEFAULT_SITE_URL)
        os.environ["FRONTEND_URL"] = "https://staging.example.com/"
        check("an https FRONTEND_URL is used", R.site_url() == "https://staging.example.com")
    finally:
        if saved is None:
            os.environ.pop("FRONTEND_URL", None)
        else:
            os.environ["FRONTEND_URL"] = saved


def test_no_health_fields_in_templates_or_contexts():
    seen = set()
    for p in _all_template_files():
        names = template_variables(p.read_text())
        seen |= names
        kind = p.name.split(".", 1)[0]
        bad = [n for n in names if n not in ALLOWED_VARS | KIND_ONLY_VARS.get(kind, set())]
        check(f"{p.name}: only known variables", not bad, str(bad))
        hits = [n for n in names for f in FORBIDDEN if f in n.lower() and n not in NOT_HEALTH]
        check(f"{p.name}: no health-like variable names", not hits, str(hits))
    for name, k in K.KINDS.items():
        keys = set(k.context_keys) | set(k.sample)
        hits = [n for n in keys for f in FORBIDDEN if f in n.lower() and n not in NOT_HEALTH]
        check(f"{name}: no health-like context keys", not hits, str(hits))
    check("base context is only links", set(R.base_context()) <= ALLOWED_VARS, str(R.base_context()))
    check("the scan found the variables", {"email", "sign_in_url", "body"} <= seen, str(seen))


def test_only_two_kinds_carry_text():
    """HUD-118, HUD-43: two kinds, and only two, render caller-built blocks
    and are rechecked at send. A third needs its own review."""
    check("the exempt set is exactly support_reply_thread and weekly_digest",
          EXEMPT_KINDS == {"support_reply_thread", "weekly_digest"})
    check("only the exempt kinds have blocks",
          {n for n, k in K.KINDS.items() if k.blocks is not None} == EXEMPT_KINDS)
    check("only the exempt kinds have a send-time check",
          {n for n, k in K.KINDS.items() if k.before_send is not None} == EXEMPT_KINDS)
    check("render's allow-list is those kinds alone", R.BLOCKS_KINDS == frozenset(EXEMPT_KINDS))
    check("only support_reply_thread has reply and thread keys",
          [n for n, k in K.KINDS.items() if {"reply", "thread"} & set(k.context_keys)] == ["support_reply_thread"])
    check("only weekly_digest has a facts key",
          [n for n, k in K.KINDS.items() if "facts" in k.context_keys] == ["weekly_digest"])
    check("only weekly_digest is own-address only",
          [n for n, k in K.KINDS.items() if k.own_address] == ["weekly_digest"])
    check("weekly_digest is not retried on an unknown outcome", not K.KINDS["weekly_digest"].retry_unknown)
    for name, k in K.KINDS.items():
        if name in EXEMPT_KINDS:
            continue
        r = R.render(name, k.sample)
        body = (r.subject + r.text + r.html).lower()
        hits = [w for w in BODY_HEALTH_WORDS if w in body]
        check(f"{name}: no health words in its rendered sample", not hits, str(hits))
    saved = dict(K.KINDS)
    K.KINDS["sneaky"] = K.Kind("sneaky", context_keys=frozenset({"reply"}),
                               blocks=lambda ctx: {"reply": ("x", "<script>x</script>")})
    try:
        R.render("sneaky", {"reply": "x"})
        check("another kind with blocks is refused at render", False)
    except ValueError:
        check("another kind with blocks is refused at render", True)
    finally:
        K.KINDS.clear()
        K.KINDS.update(saved)


def test_weekly_digest_renders_and_refuses_genetic_keys():
    k = K.KINDS["weekly_digest"]
    r = R.render("weekly_digest", k.sample, unsubscribe_url="https://example.com/api/mail/unsubscribe?a=x&c=digest&t=y")
    check("digest subject carries no number or health word", r.subject == "Your week in Autome", r.subject)
    check("digest text has the sleep sentence and the change",
          "- Sleep averaged 6.9 hours a night, down 12% from the week before." in r.text, r.text)
    check("digest text has the cross-source sentence",
          "- Sleep averaged 6.2 hours after 3 nights with alcohol logged and 7.4 hours after 3 nights without." in r.text)
    check("digest HTML carries the same facts", "Sleep averaged 6.9 hours a night" in r.html)
    check("digest says which days it covers, in US dates", r.text.startswith("Oct 19 to Oct 25, from your own data:\n"), r.text)
    check("digest says how many days the food average covers",
          "- Your logged food averaged 2,140 calories on the 6 days you logged it, down 7% from the week before." in r.text, r.text)
    try:
        R.render("weekly_digest", {"facts": k.sample["facts"], "period": "last week"})
        check("digest refuses a free-text period", False)
    except ValueError:
        check("digest refuses a free-text period", True)
    check("digest has the visible unsubscribe", "unsubscribe" in r.text.lower() and "unsubscribe" in r.html.lower())
    for bad in ("genotype", "rsid", "apoe", "prs", "pgx", "finding", "score"):
        try:
            R.render("weekly_digest", {"facts": [{"metric": bad, "value": 1}]})
            check(f"digest refuses a {bad} fact", False)
        except ValueError:
            check(f"digest refuses a {bad} fact", True)
        try:
            R.render("weekly_digest", {"facts": k.sample["facts"], bad: "x"})
            check(f"digest refuses a {bad} context key", False)
        except ValueError:
            check(f"digest refuses a {bad} context key", True)
    for label, facts in (("an extra key in a fact", [{"metric": "steps", "value": 1, "note": "x"}]),
                         ("a text value", [{"metric": "steps", "value": "lots"}]),
                         ("a duplicate metric", [{"metric": "steps", "value": 1}, {"metric": "steps", "value": 2}]),
                         ("no facts", [])):
        try:
            R.render("weekly_digest", {"facts": facts})
            check(f"digest refuses {label}", False)
        except ValueError:
            check(f"digest refuses {label}", True)
    evil = R.render("weekly_digest", {"facts": [{"metric": "steps", "value": 1}], "period": "Oct 19 to Oct 25"})
    check("digest HTML is escaped (no raw markup from values)", "<script" not in evil.html)


def test_no_remote_loads_or_tracking():
    for p in _all_template_files():
        t = p.read_text().lower()
        check(f"{p.name}: no images", "<img" not in t and "background-image" not in t and "url(" not in t)
        check(f"{p.name}: no external stylesheet or script",
              "<link" not in t and "<script" not in t and "@import" not in t)
        hrefs = re.findall(r'href="([^"]*)"', t)
        check(f"{p.name}: links are our own variables only",
              all(h in OWN_LINKS for h in hrefs), str(hrefs))
        check(f"{p.name}: no hardcoded hosts", "http://" not in t and "https://" not in t)


def test_us_english_and_no_unsubscribe_on_account_mail():
    uk = re.compile(r"\b(colour|favour|organis|analys|cancell|haemo|centre|licence|whilst)\w*", re.I)
    for p in _all_template_files():
        t = p.read_text()
        check(f"{p.name}: US spelling", not uk.search(t), str(uk.findall(t)))
    for name, k in K.KINDS.items():
        r = R.render(name, k.sample)
        if k.category is None:
            check(f"{name}: transactional, no unsubscribe", "unsubscribe" not in (r.text + r.html).lower())
            for f in (f"{name}.txt", f"{name}.html"):
                check(f"{f}: no unsubscribe_url", "unsubscribe_url" not in (R.TEMPLATE_DIR / f).read_text())


def test_category_kinds_carry_a_visible_unsubscribe():
    """HUD-320: a kind with a category shows its unsubscribe link in both
    parts (enqueue adds the List-Unsubscribe headers; test_mail_outbox.py)."""
    cats = [n for n, k in K.KINDS.items() if k.category]
    check("at least one category kind exists (gratitude_prompt)", "gratitude_prompt" in cats, cats)
    for name in cats:
        for f in (f"{name}.txt", f"{name}.html"):
            check(f"{f}: has ${{unsubscribe_url}}", "${unsubscribe_url}" in (R.TEMPLATE_DIR / f).read_text())
        link = "https://example.com/api/mail/unsubscribe?a=eA&c=x&t=y"
        r = R.render(name, K.KINDS[name].sample, unsubscribe_url=link)
        check(f"{name}: the recipient's link is in the text", link in r.text)
        check(f"{name}: and escaped in the HTML", link.replace("&", "&amp;") in r.html)
    try:
        R.render("gratitude_prompt", {"unsubscribe_url": "https://evil.example"})
        check("a caller can't pass unsubscribe_url as context", False)
    except ValueError:
        check("a caller can't pass unsubscribe_url as context", True)


def test_gratitude_prompt_copy():
    r = R.render("gratitude_prompt")
    check("gratitude subject", r.subject == "What are you grateful for today?", r.subject)
    check("gratitude footer (text)", "You're getting this because the gratitude journal is on in Autome. "
          "Turn it off in Settings, or unsubscribe from reminder emails:\n" in r.text, r.text)
    check("gratitude footer (HTML) and link text",
          "Turn it off in Settings, or unsubscribe from reminder emails:" in r.html
          and ">Unsubscribe from reminder emails</a>" in r.html, r.html)
    check("gratitude text asks the question and links to the journal",
          r.text.startswith("What are you grateful for today?\n\nWrite it down:\n"
                            "https://example.com/gratitude\n"), repr(r.text))
    check("gratitude HTML links to the journal",
          'href="https://example.com/gratitude"' in r.html and ">Write it down</a>" in r.html)
    check("gratitude: a reminder, not retried on unknown", K.KINDS["gratitude_prompt"].category == "reminders"
          and not K.KINDS["gratitude_prompt"].retry_unknown and not K.KINDS["gratitude_prompt"].context_keys)


def test_reply_to_not_hardcoded_in_templates():
    for p in _all_template_files():
        check(f"{p.name}: no reply address in the copy", "@" not in p.read_text().replace("${", ""))


def test_preview_route_is_operator_only():
    from backend.routers import email_admin as A
    for fn in (A.list_previews, A.preview):
        dep = inspect.signature(fn).parameters["user"].default
        check(f"{fn.__name__} requires an operator", getattr(dep, "dependency", None).__name__ == "require_operator")
    resp = A.preview("waitlist_approved", "html", user=None)
    check("preview renders HTML with a no-load CSP",
          b"Sign in" in resp.body and "default-src 'none'" in resp.headers["content-security-policy"])
    txt = A.preview("waitlist_confirmation", "text", user=None)
    check("text preview has the subject", txt.body.decode().startswith("Subject: "))
    try:
        A.preview("nope", "html", user=None)
        check("unknown kind 404s", False)
    except Exception as e:
        check("unknown kind 404s", getattr(e, "status_code", None) == 404)


def test_cron_doors_check_the_token():
    from backend.routers import email_admin as A

    class Req:
        def __init__(self, host, auth=""):
            self.client = type("C", (), {"host": host})()
            self.headers = {"authorization": auth}
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory() as d:
        tok = Path(d) / "t"
        tok.write_text("cron-secret\n")
        saved = A.CRON_TOKEN_FILE
        A.CRON_TOKEN_FILE = tok
        kicked = []
        saved_kick = A.kick_after_commit
        A.kick_after_commit = lambda: kicked.append(1)
        try:
            for label, req in (("remote host", Req("203.0.113.9", "Bearer cron-secret")),
                               ("wrong token", Req("127.0.0.1", "Bearer nope")),
                               ("no token", Req("127.0.0.1"))):
                try:
                    A.cron_dispatch(req)
                    check(f"{label} refused", False)
                except Exception as e:
                    check(f"{label} refused (404)", getattr(e, "status_code", None) == 404)
            check("refusals kick nothing", not kicked)
            check("loopback + token kicks", A.cron_dispatch(Req("127.0.0.1", "Bearer cron-secret")) == {"kicked": True}
                  and kicked == [1])
            try:
                A.cron_retention(Req("203.0.113.9", "Bearer cron-secret"))
                check("retention door refuses a remote host", False)
            except Exception as e:
                check("retention door refuses a remote host", getattr(e, "status_code", None) == 404)
            src = inspect.getsource(A._cron_caller)
            check("the token is compared as bytes", ".encode()" in src and "compare_digest" in src)
            os.environ.pop("EMAIL_PROVIDER", None)
            check("events skip without the cloudflare provider",
                  "skipped" in A.cron_events(Req("127.0.0.1", "Bearer cron-secret")))
        finally:
            A.CRON_TOKEN_FILE = saved
            A.kick_after_commit = saved_kick


def test_caddy_keeps_loopback_routes_and_preview_csp():
    caddy = open(os.path.join(ROOT, "Caddyfile")).read()
    check("Caddy 404s the loopback-only routes from outside",
          "@loopback_only path /api/internal/* /api/insights/life/daily" in caddy
          and 'respond @loopback_only "Not found" 404' in caddy)
    route = caddy[caddy.index("route {"):]
    check("first thing in the route block", route.index("respond @loopback_only") < route.index("respond @direct"))
    check("site CSP defers to one the app set", "?Content-Security-Policy" in caddy)
    for script in ("email-dispatch.sh", "email-events.sh", "email-retention.sh", "life-insights-daily.sh"):
        text = open(os.path.join(ROOT, "scripts", script)).read()
        check(f"{script} dials uvicorn directly", "http://127.0.0.1:8001/api/" in text)
    for script in ("email-dispatch.sh", "email-events.sh", "email-retention.sh"):
        text = open(os.path.join(ROOT, "scripts", script)).read()
        check(f"{script} passes the token on stdin", "-H @-" in text and "Bearer $(cat" not in text.split("printf")[0])


def test_tables_are_denied_to_the_sql_tool():
    src = open(os.path.join(ROOT, "mcp_server", "dna_server.py")).read()
    denied = src[src.index("_SQL_DENIED_TABLES = {"):src.index("_SQL_CARRIED_TABLES")]
    rest = src[src.index("_SQL_CARRIED_TABLES"):src.index("_SQL_TOKEN_RE")]
    for t in ("email_outbox", "email_events", "email_suppressions", "email_preferences"):
        check(f"{t} is denied", f'"{t}"' in denied)
        check(f"{t} is in no other list", f'"{t}"' not in rest)
    mig = open(os.path.join(ROOT, "backend", "migrations", "m167_email_outbox.py")).read()
    for t in ("email_outbox", "email_events", "email_suppressions", "email_preferences"):
        check(f"m167 creates {t}", f"CREATE TABLE IF NOT EXISTS {t}" in mig)
    check("outbox user_id is nullable", re.search(r"\n\s*user_id\s+INTEGER,\n", mig) is not None)
    check("dedupe_key and provider_event_id are unique",
          "ON email_outbox (dedupe_key)" in mig and "ON email_events (provider_event_id)" in mig)


def _run():
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(f"\n{name}")
            try:
                fn()
            except Exception as e:  # noqa: BLE001
                import traceback
                traceback.print_exc()
                check(f"{name} raised", False, repr(e))
    print()
    if failures:
        print(f"\033[31m{len(failures)} failed\033[0m: {', '.join(failures)}")
        return 1
    print("\033[32mall passed\033[0m")
    return 0


if __name__ == "__main__":
    sys.exit(_run())
