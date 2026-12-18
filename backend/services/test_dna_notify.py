#!/usr/bin/env python3
"""The DNA-finished email (HUD-302): when it sends, and when it must not.

`python backend/services/test_dna_notify.py`. No database: the upload jobs,
insights runs and users are a small stand-in around the email outbox fake.
"""

import copy
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")
os.environ.setdefault("JWT_SECRET_KEY", "test-secret")
os.environ["EMAIL_KICK"] = "0"
os.environ.pop("EMAIL_PROVIDER", None)

from backend.services import dna_notify as N  # noqa: E402
from backend.services.mail import render as R  # noqa: E402
from backend.testing.fake_mail_db import FakeMailDB, _Result  # noqa: E402

failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


class DB(FakeMailDB):
    """FakeMailDB plus upload_jobs, dna_insights_runs and users, answering
    the statements dna_notify issues by their shape."""

    def __init__(self):
        super().__init__()
        self.state.update(jobs={}, runs={}, users={7: "pat@example.com", 8: "sam@example.com"})
        self._committed = {k: dict(v) if isinstance(v, dict) else list(v) for k, v in self.state.items()}
        self.t = 0
        self._sp = []
        self.failed_days = None

    def tick(self):
        self.t += 1
        return self.t

    def add_job(self, jid, uid=7, status="processing"):
        self.state["jobs"][jid] = dict(id=jid, user_id=uid, status=status, error_code=None, notify_from=None,
                                       notify_failed_at=None, notify_ready_at=None, notify_closed_at=None,
                                       notify_failed_stage=None)

    def set_run(self, uid, status, error=None, started=None):
        self.state["runs"][uid] = dict(status=status, error_message=error,
                                       started_at=self.tick() if started is None else started)

    def execute(self, sql, params=()):
        q = " ".join(sql.split())
        p = list(params or ())
        J, R_ = self.state["jobs"], self.state["runs"]
        if self.fail_on and self.fail_on in q:
            raise RuntimeError(f"injected failure on {self.fail_on!r}")
        if q.startswith("SAVEPOINT"):
            self._sp.append((q.split()[1], copy.deepcopy(self.state)))
            return _Result([])
        if q.startswith("RELEASE SAVEPOINT"):
            name = q.split()[2]
            while self._sp and self._sp.pop()[0] != name:
                pass
            return _Result([])
        if q.startswith("ROLLBACK TO SAVEPOINT"):
            name = q.split()[3]
            while self._sp[-1][0] != name:
                self._sp.pop()
            self.state = copy.deepcopy(self._sp[-1][1])
            return _Result([])
        if q.startswith("UPDATE upload_jobs SET notify_from"):
            j = J.get(p[0])
            if not j:
                return _Result([])
            j["notify_from"] = j["notify_from"] or self.tick()
            j["notify_failed_stage"] = None
            return _Result([{"user_id": j["user_id"]}])
        if q.startswith("UPDATE upload_jobs SET notify_closed_at = CURRENT_TIMESTAMP WHERE user_id"):
            for j in J.values():
                if j["user_id"] == p[0] and j["id"] != p[1] and j["notify_from"] and not j["notify_closed_at"] \
                        and not j["notify_ready_at"]:
                    j["notify_closed_at"] = self.tick()
            return _Result([])
        if q.startswith("UPDATE upload_jobs SET notify_closed_at = CURRENT_TIMESTAMP WHERE id"):
            J[p[0]]["notify_closed_at"] = self.tick()
            return _Result([])
        if q.startswith("UPDATE upload_jobs SET notify_failed_stage"):
            j = J[p[1]]
            if j["notify_from"]:
                j["notify_failed_stage"] = j["notify_failed_stage"] or p[0]
            return _Result([])
        if q.startswith("UPDATE upload_jobs SET notify_ready_at") or q.startswith("UPDATE upload_jobs SET notify_failed_at"):
            col = q.split("SET ")[1].split(" ")[0]
            j = J[p[0]]
            if j[col]:
                return _Result([])
            j[col] = self.tick()
            return _Result([{"id": j["id"]}])
        if q.startswith("SELECT j.id, j.status"):
            open_ = [j for j in J.values() if j["user_id"] == p[0] and j["notify_from"]
                     and not j["notify_closed_at"] and not j["notify_ready_at"]]
            if not open_:
                return _Result([])
            j = max(open_, key=lambda x: x["notify_from"])
            r = R_.get(p[0])
            return _Result([dict(j, run_status=r and r["status"], run_error=r and r["error_message"],
                                 run_ours=bool(r and r["started_at"] >= j["notify_from"]),
                                 failed_days=self.failed_days if j["notify_failed_at"] else None)])
        if q.startswith("SELECT email FROM users"):
            e = self.state["users"].get(p[0])
            return _Result([{"email": e}] if e else [])
        if q.startswith("SELECT 1 FROM upload_jobs j JOIN dna_insights_runs"):
            r = R_.get(p[0])
            ok = [j for j in J.values() if j["user_id"] == p[0] and j["notify_from"] and not j["notify_closed_at"]
                  and not j["notify_ready_at"] and r and r["started_at"] >= j["notify_from"]
                  and r["status"] in ("generating", "pending")]
            return _Result([{"?": 1}] if ok else [])
        return super().execute(sql, params)

    def rows(self, kind=None):
        return [r for r in self.state["outbox"] if kind is None or r["kind"] == kind]


import backend.services.account_data as _A  # noqa: E402
ORIGINAL_ALERT = _A.alert_operators
alerts: list = []
kicks: list = []


def _stub():
    import backend.services.account_data as A
    import backend.services.mail.outbox as O
    A.alert_operators = lambda message, title="x": alerts.append((title, message))
    O.kick_after_commit = lambda: kicks.append(1)


def finish(db, uid=7, **kw):
    ev = N.evaluate(db, uid, **kw)
    db.commit()
    N.after_commit(ev)
    return ev


# ─── the decision ─────────────────────────────────────────────────────

def test_decide():
    d = N.decide
    check("import failure fails", d("failed", None, None, None, False) == N.Decision(N.FAILED, "import"))
    check("a stage failure fails", d("completed", "qc", None, None, False) == N.Decision(N.FAILED, "qc"))
    check("a crashed worker's stage failure fails before the job is marked",
          d("processing", "import", None, None, False) == N.Decision(N.FAILED, "import"))
    check("still importing waits", d("processing", None, None, None, False).action == N.WAIT)
    check("insights running waits", d("completed", None, "generating", None, True).action == N.WAIT)
    check("an older run does not count", d("completed", None, "complete", None, False).action == N.WAIT)
    check("no run at all waits from a run's end", d("completed", None, None, None, False).action == N.WAIT)
    check("no run at all closes when the worker returns",
          d("completed", None, "complete", None, False, job_finished=True).action == N.CLOSE)
    check("insights complete is ready", d("completed", None, "complete", None, True).action == N.READY)
    check("insights failed fails", d("completed", None, "failed", "boom", True) == N.Decision(N.FAILED, "insights"))
    check("a cancel closes", d("completed", None, "failed", "Cancelled. The previous", True).action == N.CLOSE)


# ─── the flows ────────────────────────────────────────────────────────

def test_success_after_insights_only():
    db = DB()
    db.add_job("j1")
    N.watch("j1", conn=db)
    db.state["jobs"]["j1"]["status"] = "completed"
    db.set_run(7, "generating")
    check("not while the insights run", finish(db) == [] and db.rows() == [])
    check("the page says an email is coming", N.email_pending(db, 7))
    db.set_run(7, "complete", started=db.state["runs"][7]["started_at"])
    ev = finish(db)
    rows = db.rows("dna_ready")
    check("one dna_ready once the insights are done", len(ev) == 1 and len(rows) == 1 and not db.rows("dna_failed"))
    check("to the account address, keyed by upload", rows[0]["to_address"] == "pat@example.com"
          and rows[0]["dedupe_key"] == "dna_ready:j1")
    check("queued in the same commit as the status", db.log[-1] == "commit" and kicks)
    check("asking again sends nothing", finish(db) == [] and len(db.rows()) == 1)
    check("nothing pending any more", not N.email_pending(db, 7))


def test_ready_is_not_sent_for_an_older_run():
    db = DB()
    db.set_run(7, "complete")            # the previous genome's run
    db.add_job("j1", status="completed")
    N.watch("j1", conn=db)
    check("last genome's finished run is not this one's", finish(db) == [] and db.rows() == [])


def test_reanalysis_sends_nothing():
    db = DB()
    db.add_job("j1")
    N.watch("j1", conn=db)
    db.state["jobs"]["j1"]["status"] = "completed"
    db.set_run(7, "generating")
    db.set_run(7, "complete", started=db.state["runs"][7]["started_at"])
    finish(db)
    db.set_run(7, "generating")          # PROMPT_VERSION bump, operator re-run
    db.set_run(7, "complete")
    check("a re-run after success is silent", finish(db) == [] and len(db.rows()) == 1)
    db2 = DB()
    db2.add_job("old", status="completed")   # uploaded before m221: never marked
    db2.set_run(7, "generating")
    db2.set_run(7, "complete")
    check("an unmarked upload is never emailed (no backfill)", finish(db2) == [] and db2.rows() == [])


def test_failure_then_success():
    db = DB()
    db.add_job("j1")
    N.watch("j1", conn=db)
    db.state["jobs"]["j1"]["status"] = "completed"
    db.set_run(7, "failed", error="no insights survived generation — is the channel up?")
    ev = finish(db)
    check("one dna_failed, no dna_ready", len(db.rows("dna_failed")) == 1 and not db.rows("dna_ready"))
    check("keyed dna_failed:<upload>", db.rows("dna_failed")[0]["dedupe_key"] == "dna_failed:j1")
    check("one operator alert, with user id, upload, stage and error",
          len(alerts) == 1 and "user 7" in alerts[0][1] and "j1" in alerts[0][1]
          and "stage insights" in alerts[0][1] and "no insights survived" in alerts[0][1], str(alerts))
    check("no address in the alert", "@" not in alerts[0][1])
    check("asking again sends nothing more", finish(db) == [] and len(db.rows()) == 1 and len(alerts) == 1)
    db.set_run(7, "generating")          # the operator re-runs it
    check("waits while it re-runs", finish(db) == [])
    db.set_run(7, "complete", started=db.state["runs"][7]["started_at"])
    finish(db)
    check("the re-run to success sends dna_ready",
          len(db.rows("dna_ready")) == 1 and len(db.rows("dna_failed")) == 1)
    check("and a failure is never sent after it", finish(db) == [])


def test_import_failure_and_stage_failure():
    db = DB()
    db.add_job("j1")
    N.watch("j1", conn=db)
    db.state["jobs"]["j1"].update(status="failed", error_code="malformed_input")
    finish(db, job_finished=True)
    check("a failed import sends dna_failed", len(db.rows("dna_failed")) == 1 and not db.rows("dna_ready"))
    check("the alert names the import stage and code", "stage import" in alerts[-1][1]
          and "malformed_input" in alerts[-1][1])
    db = DB()
    db.add_job("j2")
    N.watch("j2", conn=db)
    db.state["jobs"]["j2"]["notify_failed_stage"] = "qc"
    db.state["jobs"]["j2"]["status"] = "completed"
    finish(db, job_finished=True)
    check("a QC stop sends dna_failed, never dna_ready", len(db.rows("dna_failed")) == 1 and not db.rows("dna_ready"))


def test_closed_without_email():
    db = DB()
    db.add_job("j1", status="completed")
    N.watch("j1", conn=db)
    check("an array kept beside a whole genome (no run) is closed silently",
          finish(db, job_finished=True) == [] and db.rows() == []
          and db.state["jobs"]["j1"]["notify_closed_at"])
    db = DB()
    db.add_job("j1", status="completed")
    N.watch("j1", conn=db)
    db.set_run(7, "failed", error="Cancelled. The previous insights were kept; press Regenerate to start again.")
    check("a cancel sends nothing", finish(db) == [] and db.rows() == [])
    db = DB()
    db.add_job("a", status="completed")
    N.watch("a", conn=db)
    db.add_job("b", status="completed")
    N.watch("b", conn=db)
    check("a newer upload supersedes the older one", db.state["jobs"]["a"]["notify_closed_at"]
          and not db.state["jobs"]["b"]["notify_closed_at"])
    db.add_job("c", uid=8, status="completed")
    N.watch("c", conn=db)
    check("another person's upload is left alone", not db.state["jobs"]["b"]["notify_closed_at"])


def test_dedupe_and_failed_enqueue():
    db = DB()
    from backend.services.mail import outbox as O
    O.enqueue(db, "dna_ready", "pat@example.com", dedupe_key="dna_ready:j1", user_id=7)
    db.add_job("j1", status="completed")
    N.watch("j1", conn=db)
    db.set_run(7, "complete")
    finish(db)
    check("an existing key means one row", len(db.rows("dna_ready")) == 1)
    db = DB()
    db.add_job("j1", status="completed")
    N.watch("j1", conn=db)
    db.set_run(7, "complete")
    db.fail_on = "INSERT INTO email_outbox"
    check("a failed enqueue queues nothing and does not raise", finish(db) == [] and db.rows() == [])
    check("and does not use up the send", db.state["jobs"]["j1"]["notify_ready_at"] is None)
    db.fail_on = None
    finish(db)
    check("the next check sends it", len(db.rows("dna_ready")) == 1)


def test_alert_error_is_guarded():
    check("a long error is cut", len(N._safe_error("x" * 500)) <= N.ERROR_MAX)
    check("an empty error has a stand-in", N._safe_error("") == "(no message)")
    withheld = N._safe_error("could not read rs429358 genotype CT")
    check("genotype-looking text is withheld", "rs429358" not in withheld, withheld)


def test_failed_mark_expires():
    d = N.decide
    check("a re-run within the grace sends the success email",
          d("completed", None, "complete", None, True, failed_days=1.0).action == N.READY)
    check("an operator re-run weeks later does not",
          d("completed", None, "complete", None, True, failed_days=N.FAILED_GRACE_DAYS + 1).action == N.CLOSE)
    check("a run that began before the worker returned does not count",
          d("completed", None, "generating", None, False, job_finished=True).action == N.CLOSE)
    db = DB()
    db.add_job("j1")
    N.watch("j1", conn=db)
    db.state["jobs"]["j1"]["status"] = "completed"
    db.set_run(7, "failed", error="boom")
    finish(db)
    db.set_run(7, "complete")
    db.failed_days = 30.0
    check("end to end: a month later, silence", finish(db) == [] and not db.rows("dna_ready"))


def test_evaluate_never_takes_the_caller_down():
    db = DB()
    db.add_job("j1", status="completed")
    N.watch("j1", conn=db)
    db.set_run(7, "complete")
    db.fail_on = "SELECT j.id, j.status"      # the column is missing, say
    check("a failing query is swallowed", N.evaluate(db, 7) == [])
    check("and the savepoint is rolled back, not left open", not db._sp)
    db.fail_on = None
    check("the next call works", len(N.evaluate(db, 7)) == 1)


def test_worker_wrapper():
    calls = []
    saved = (N.watch, N.check, N.note_failure)
    N.watch = lambda jid, conn=None: calls.append(("watch", jid))
    N.check = lambda uid, job_finished=False: calls.append(("check", uid, job_finished))
    N.note_failure = lambda jid, stage: calls.append(("fail", jid, stage))
    try:
        @N.watched
        def ok(job_id, path, user_id, source="bundle"):
            calls.append(("ran", source))
            return "done"

        @N.watched
        def boom(job_id, path, user_id):
            raise RuntimeError("x")
        check("returns the worker's value", ok("j", "/p", "7", source="gc") == "done")
        check("marks first, decides last",
              calls == [("watch", "j"), ("ran", "gc"), ("check", "7", True)], str(calls))
        calls.clear()
        try:
            boom("j", "/p", "7")
            check("the exception still propagates", False)
        except RuntimeError:
            check("the exception still propagates", True)
        check("a crash is noted and still decided", calls == [("watch", "j"), ("fail", "j", "import"),
                                                          ("check", "7", True)], str(calls))
    finally:
        N.watch, N.check, N.note_failure = saved


def test_real_modules_wire_up():
    """Imports the real modules: the NameError a missing import makes in a
    route is invisible to a test that only calls dna_notify."""
    import backend.routers.insights as RI
    check("the insights route has email_pending", RI.email_pending is N.email_pending)
    import inspect

    check("the operator alert keeps its old title", inspect.signature(ORIGINAL_ALERT)
          .parameters["title"].default == "Account deletion needs a look")
    import backend.services.dna_insights as DI
    check("a stale run heals into a check", "_notify_check(user_id)" in inspect.getsource(DI.heal_stale_run))


# ─── the email itself ─────────────────────────────────────────────────

def test_templates():
    r = R.render("dna_ready")
    check("ready subject", r.subject == "Your DNA results are ready.", r.subject)
    check("ready button", "See your DNA results" in r.html and "See your DNA results" in r.text)
    f = R.render("dna_failed")
    check("failed subject", f.subject == "We couldn't finish processing your DNA file.", f.subject)
    for name, m in (("dna_ready", r), ("dna_failed", f)):
        body = (m.subject + m.html + m.text).lower()
        check(f"{name}: nothing about the genome or its source",
              not any(w in body for w in ("risk", "carrier", "23andme", "ancestry", "apoe", "variant", "genotype")))
        check(f"{name}: links to the DNA page", "/dna" in m.text)
        check(f"{name}: no unsubscribe", "unsubscribe" not in body)


# ─── the wiring ───────────────────────────────────────────────────────

def test_wiring():
    def src(*p):
        return open(os.path.join(ROOT, *p)).read()
    up = src("backend", "routers", "upload_dna.py")
    for job, fn in (("vcf", "_process_vcf_background"), ("genome", "_process_genome_background"),
                    ("array", "_process_array_background")):
        check(f"{fn} is watched", f"@dna_notify.watched\n@_usage.genome_job(\"{job}\")\ndef {fn}(" in up)
    gen = src("backend", "services", "dna_insights.py")
    i = gen.index("notify_events = dna_notify.evaluate(conn, user_id)")
    check("the success email is queued before the run's own commit",
          gen.index("conn.commit()", i) > i and "UPDATE dna_insights_runs" in gen[:i][-1200:])
    check("failure and cancel re-check", gen.count("_notify_check(user_id)") >= 3)
    check("a QC stop is noted", "dna_notify.note_failure(job_id, \"qc\")" in src("backend", "services", "genome_bundle.py"))


def _run():
    _stub()
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    for name, fn in tests:
        print(name)
        alerts.clear()
        kicks.clear()
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            import traceback
            traceback.print_exc()
            check(f"{name} ran", False, repr(e))
    print(f"\n{len(failures)} failure(s)" if failures else "\nall ok")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
