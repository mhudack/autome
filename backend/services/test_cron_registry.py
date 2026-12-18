#!/usr/bin/env python3
"""The app's own cron jobs (services/cron_registry.py). The routine-fire
workflow it also pinned (HUD-238) was removed in HUD-455. Moved here from scripts/test_monitor.py when the
5-minute monitor was removed.

`python backend/services/test_cron_registry.py`. No network, no database.
Pins:
  * a required job is added once, matched by id or script, and a disabled
    copy is left alone; other jobs and the file's shape are kept;
  * a retired job is removed, matched by id or script, and the monitor is
    on the retired list, so the crontab no longer runs a deleted script;
  * an unreadable jobs file is never overwritten;
  * every writer of jobs.json shares one lock.
"""

import importlib.util
import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT))
from backend.services import cron_registry as cr  # noqa: E402

failures: list[str] = []

OTHER = {"id": "aaaa", "name": "email dispatch", "enabled": True,
         "schedule": {"kind": "cron", "expr": "* * * * *"},
         "shell": "/data/FullDNA/scripts/email-dispatch.sh"}
JOB = {"id": "bbbb", "name": "nightly", "enabled": True,
       "schedule": {"kind": "cron", "expr": "0 3 * * *"},
       "shell": "/data/FullDNA/scripts/nightly.sh"}
OLD = {"id": "cccc", "name": "old", "shell": "/data/FullDNA/scripts/old.sh"}
MONITOR_SHELL = "/data/FullDNA/scripts/monitor.py"


def check(name, ok, detail=""):
    print(("  ok  " if ok else "  FAIL ") + name + ("" if ok else f": {detail}"))
    if not ok:
        failures.append(name)


def test_required_jobs():
    with tempfile.TemporaryDirectory() as d:
        jf = Path(d) / "jobs.json"
        jf.write_text(json.dumps({"version": 1, "jobs": [OTHER]}))
        check("adds a missing job", cr.ensure_jobs(jf, (JOB,), ()) == ["added nightly"])
        data = json.loads(jf.read_text())
        check("keeps the other job and the file's shape",
              data["version"] == 1 and data["jobs"][0] == OTHER and len(data["jobs"]) == 2, data)
        before = jf.read_text()
        check("second run changes nothing", cr.ensure_jobs(jf, (JOB,), ()) == [] and jf.read_text() == before)

        data["jobs"][1]["enabled"] = False
        data["jobs"][1]["id"] = "someone-else"
        jf.write_text(json.dumps(data))
        check("a job with the same script, disabled, is left alone",
              cr.ensure_jobs(jf, (JOB,), ()) == [] and json.loads(jf.read_text())["jobs"][1]["enabled"] is False)

        jf.write_text(json.dumps([OTHER]))
        cr.ensure_jobs(jf, (JOB,), ())
        check("a bare list stays a list", isinstance(json.loads(jf.read_text()), list))

        jf.write_text("{not json")
        check("unreadable file is never overwritten",
              cr.ensure_jobs(jf, (JOB,), (OLD,)) == [] and jf.read_text() == "{not json")

        jf.unlink()
        cr.ensure_jobs(jf, (JOB,), ())
        check("missing file is created with the job", len(json.loads(jf.read_text())) == 1)
        check("no directory (development) does nothing",
              cr.ensure_jobs(Path(d) / "absent" / "jobs.json", (JOB,), ()) == [])


def test_retired_jobs():
    with tempfile.TemporaryDirectory() as d:
        jf = Path(d) / "jobs.json"
        jf.write_text(json.dumps({"version": 1, "jobs": [OTHER, dict(OLD, enabled=True)]}))
        check("removes a retired job by id", cr.ensure_jobs(jf, (), (OLD,)) == ["removed old"])
        data = json.loads(jf.read_text())
        check("keeps the other job and the file's shape",
              data["version"] == 1 and data["jobs"] == [OTHER], data)
        check("second run changes nothing", cr.ensure_jobs(jf, (), (OLD,)) == [])

        jf.write_text(json.dumps([OTHER, {"id": "hand-made", "shell": OLD["shell"]}]))
        check("removes a retired job by script", cr.ensure_jobs(jf, (), (OLD,)) == ["removed old"]
              and json.loads(jf.read_text()) == [OTHER])


def test_rescheduled_jobs():
    old = {"id": "dddd", "name": "life", "enabled": False,
           "schedule": {"kind": "cron", "expr": "30  6 * * *"},
           "shell": "/data/FullDNA/scripts/life-insights-daily.sh"}
    with tempfile.TemporaryDirectory() as d:
        jf = Path(d) / "jobs.json"
        jf.write_text(json.dumps({"version": 1, "jobs": [OTHER, old]}))
        r = cr.ensure_jobs(jf, (), (), cr.RESCHEDULED_JOBS)
        data = json.loads(jf.read_text())
        check("moves 06:30 to 04:00", r == ["rescheduled life insights daily (HUD-247)"]
              and data["jobs"][1]["schedule"]["expr"] == "0 4 * * *", data)
        check("keeps enabled flag, other jobs and shape",
              data["jobs"][1]["enabled"] is False and data["jobs"][0] == OTHER and data["version"] == 1)
        check("second run changes nothing", cr.ensure_jobs(jf, (), (), cr.RESCHEDULED_JOBS) == [])
        data["jobs"][1]["schedule"]["expr"] = "0 9 * * *"
        jf.write_text(json.dumps(data))
        check("a schedule someone changed is left alone", cr.ensure_jobs(jf, (), (), cr.RESCHEDULED_JOBS) == []
              and json.loads(jf.read_text())["jobs"][1]["schedule"]["expr"] == "0 9 * * *")
        jf.write_text(json.dumps([OTHER]))
        check("never adds a missing job", cr.ensure_jobs(jf, (), (), cr.RESCHEDULED_JOBS) == []
              and json.loads(jf.read_text()) == [OTHER])
    spec = cr.RESCHEDULED_JOBS[0]
    check("the rescheduled script exists", (ROOT / "scripts/life-insights-daily.sh").exists())
    check("target is 04:00", spec["to"] == "0 4 * * *")
    if not (ROOT / "scripts/sync-crontab.py").exists():
        return
    sc = importlib.util.spec_from_file_location("sync_crontab", ROOT / "scripts/sync-crontab.py")
    mod = importlib.util.module_from_spec(sc)
    sc.loader.exec_module(mod)
    text, _ = mod.build_crontab([{"id": "dddd", "name": "life", "schedule": {"kind": "cron", "expr": "0 4 * * *"},
                                  "shell": "/data/FullDNA/scripts/life-insights-daily.sh"}], "tok")
    check("the crontab runs on London time, so it follows the clock change",
          "\nCRON_TZ=Europe/London\n" in text and text.index("CRON_TZ") < text.index("0 4 * * *"), text)
    check("tzdata is installed for CRON_TZ to resolve", "tzdata" in (ROOT / "Dockerfile").read_text())


def test_weekly_digest_is_required_and_watchdog_retired():
    jobs = [j for j in cr.REQUIRED_JOBS if j["shell"] == "/data/FullDNA/scripts/weekly-digest.sh"]
    check("the weekly digest (HUD-43) is a required job, Mondays at 09:00, paused by default",
          len(jobs) == 1 and jobs[0]["schedule"] == {"kind": "cron", "expr": "0 9 * * 1"}
          and jobs[0]["enabled"] is False, cr.REQUIRED_JOBS)
    check("its script exists and is executable",
          os.access(ROOT / "scripts" / "weekly-digest.sh", os.X_OK))
    check("the rituals watchdog (HUD-241) is retired",
          any(j["shell"] == "/data/FullDNA/scripts/rituals-watchdog.sh" for j in cr.RETIRED_JOBS))
    check("ids are unique", len({j["id"] for j in cr.REQUIRED_JOBS}) == len(cr.REQUIRED_JOBS))


def test_monitor_is_retired():
    check("no required job runs the monitor", all(j["shell"] != MONITOR_SHELL for j in cr.REQUIRED_JOBS))
    check("the monitor is on the retired list",
          any(j["shell"] == MONITOR_SHELL and j["id"] == "6d6f6e69-746f-4200-8000-000000000238"
              for j in cr.RETIRED_JOBS), cr.RETIRED_JOBS)
    with tempfile.TemporaryDirectory() as d:
        jf = Path(d) / "jobs.json"
        installed = {"id": "6d6f6e69-746f-4200-8000-000000000238", "name": "monitor (HUD-238)",
                     "enabled": True, "schedule": {"kind": "cron", "expr": "*/5 * * * *"},
                     "shell": MONITOR_SHELL}
        jf.write_text(json.dumps({"version": 1, "jobs": [OTHER, installed]}))
        cr.ensure_jobs(jf)
        data = json.loads(jf.read_text())
        required_ids = {j["id"] for j in cr.REQUIRED_JOBS}
        check("the default run takes the installed monitor off the machine",
              [j for j in data["jobs"] if j["id"] not in required_ids] == [OTHER], data)
        if not (ROOT / "scripts" / "sync-crontab.py").exists():
            return
        spec = importlib.util.spec_from_file_location("sync_crontab", ROOT / "scripts" / "sync-crontab.py")
        sc = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sc)
        text, _ = sc.build_crontab(data["jobs"], "tok")
        check("and out of the crontab", "monitor.py" not in text, text)


def test_jobs_writers_share_a_lock():
    with tempfile.TemporaryDirectory() as d:
        jf = Path(d) / "jobs.json"
        jf.write_text("[]")
        done = []
        with cr.jobs_lock(jf):
            t = threading.Thread(target=lambda: done.append(cr.ensure_jobs(jf, (JOB,), ())))
            t.start()
            t.join(0.3)
            check("ensure_jobs waits while another writer holds the lock", not done and t.is_alive())
        t.join(5)
        check("and proceeds once released", done == [["added nightly"]], done)
        check("the lock is a sidecar file", (Path(d) / "jobs.json.lock").exists())
    src = (ROOT / "backend" / "routers" / "cron_jobs.py").read_text()
    body = src[src.index("def update_cron_job"):]
    body = body[:body.index("@router", 1)]
    check("the cron-jobs API takes the same lock around read and write",
          "with jobs_lock(CRON_JOBS_FILE):" in body
          and body.index("with jobs_lock") < body.index("_read_jobs()") < body.index("_write_jobs(jobs)"))


def test_no_scheduled_workflows():
    import yaml
    scheduled = []
    for p in sorted((ROOT / ".github" / "workflows").glob("*.yml")):
        on = yaml.safe_load(p.read_text())
        on = on.get(True) or on.get("on") or {}
        if isinstance(on, dict) and "schedule" in on:
            crons = [s.get("cron") for s in on["schedule"]]
            if any(c.split()[0].startswith("*") for c in crons if c):
                scheduled.append((p.name, crons))
    check("no workflow runs on a sub-hourly schedule (each run bills a minute)", not scheduled, scheduled)


def _run():
    started = time.monotonic()
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for t in tests:
        try:
            t()
        except Exception as e:
            check(t.__name__, False, f"{type(e).__name__}: {e}")
    print(f"\n{'FAILED: ' + ', '.join(failures) if failures else 'all passed'}"
          f" ({time.monotonic() - started:.1f}s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_run())
