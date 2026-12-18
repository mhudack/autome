"""Cron jobs the repo needs, installed by the app itself (HUD-238).

Shell jobs used to be registered by hand in /data/cron/jobs.json after a
deploy (docs/cost-per-user.md). That needs a shell on production, which the
dev box doesn't have beyond server-reload.sh. So the app, on startup (every
boot and every reload, since uvicorn restarts into new code), makes sure each
job listed here is present. The root watcher (scripts/cron-sync-watcher.py)
sees jobs.json change and rewrites /etc/cron.d/fulldna-jobs, the same path
an edit through the cron-jobs API takes.

Idempotent: a required job is matched by its fixed id or by its script
path, and if either is present it is left exactly as it is (so a job someone
disabled stays disabled). A rescheduled job moves only if it still has the
old time. A retired job, matched the same way, is removed, so
taking a job out of the repo takes it off the machine too instead of leaving
cron running a script that no longer exists. Other jobs and the file's
top-level shape are kept. No jobs file directory (development) means nothing
to do.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import logging
import os
from pathlib import Path

logger = logging.getLogger(__name__)

JOBS_FILE = Path(os.environ.get("CRON_JOBS_FILE", "/data/cron/jobs.json"))

# Each job carries a fixed id, so a second install recognizes the first.
REQUIRED_JOBS: tuple[dict, ...] = (
    # The daily gratitude prompt (HUD-320): each minute, prompts whoever has
    # the journal on and is in their reminder window, once a local day.
    # A loopback call; docs/recurring.md `cron/gratitude-prompts`. Approved by
    # the user on HUD-320, Oct 19 and Oct 20 2026.
    {"id": "67726174-6974-4400-8000-000000000320", "name": "gratitude prompts (HUD-320)",
     "enabled": True, "schedule": {"kind": "cron", "expr": "* * * * *"},
     "shell": "/data/FullDNA/scripts/gratitude-prompts.sh"},
    # The weekly digest (HUD-43): Mondays at 09:00, asks the app to email and
    # push each opted-in person their week from their own tracked numbers.
    # Installed disabled by default (matching the previous ritual's
    # enabled_by_default = false) until enabled in Settings -> Cron jobs.
    # A loopback call; docs/recurring.md `cron/weekly-digest`.
    {"id": "7765656b-6c79-6469-6765-737400000043", "name": "weekly digest (HUD-43)",
     "enabled": False, "schedule": {"kind": "cron", "expr": "0 9 * * 1"},
     "shell": "/data/FullDNA/scripts/weekly-digest.sh"},
)

# Jobs this registry once installed and the repo no longer has. Keep an entry
# until every machine has booted past its removal; it costs nothing after.
RETIRED_JOBS: tuple[dict, ...] = (
    # The 5-minute production monitor (HUD-238), removed Oct 15 2026: the
    # script is gone, so the job would fail every five minutes.
    {"id": "6d6f6e69-746f-4200-8000-000000000238", "name": "monitor (HUD-238)",
     "shell": "/data/FullDNA/scripts/monitor.py"},
    # The rituals watchdog (HUD-241), removed with Tooling/Rituals cleanup.
    {"id": "72697475-616c-4400-8000-000000000241", "name": "rituals watchdog (HUD-241)",
     "shell": "/data/FullDNA/scripts/rituals-watchdog.sh"},
)

# Jobs that exist on the machine already (registered by hand) and move to a new
# time. Applied only when the installed job still has the old expression, so a
# schedule someone changed through the cron-jobs API is left alone, and never
# adds a job that isn't there. The generated crontab sets CRON_TZ=Europe/London
# (scripts/sync-crontab.py), so the expression is London local time on both
# sides of the clock change. Once every machine has booted past it, the entry
# does nothing and can be deleted.
RESCHEDULED_JOBS: tuple[dict, ...] = (
    # Daily life insights and narrative (HUD-247): ready before the user wakes.
    # Runs on the previous day's data; 04:00 is before the morning weigh-in
    # and the night's sleep sync. docs/recurring.md `cron/life-insights-daily`.
    {"name": "life insights daily (HUD-247)",
     "shell": "/data/FullDNA/scripts/life-insights-daily.sh",
     "from": "30 6 * * *", "to": "0 4 * * *"},
)


@contextlib.contextmanager
def jobs_lock(jobs_file: Path = JOBS_FILE):
    """Exclusive lock for a read-modify-write of jobs.json. Every writer
    takes it (this module, routers/cron_jobs.py), so an operator's toggle
    and a startup install can't each write over the other's change. A
    sidecar file, because the jobs file itself is replaced, not rewritten."""
    lock = jobs_file.with_name(jobs_file.name + ".lock")
    fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def ensure_jobs(jobs_file: Path = JOBS_FILE, required=REQUIRED_JOBS,
                retired=RETIRED_JOBS, rescheduled=RESCHEDULED_JOBS) -> list[str]:
    """Add any missing required job and remove any retired one. Returns what
    changed, as "added <name>" / "removed <name>" / "rescheduled <name>"."""
    if not jobs_file.parent.is_dir():
        return []
    with jobs_lock(jobs_file):
        return _ensure_locked(jobs_file, required, retired, rescheduled)


def _matches(job, spec) -> bool:
    return isinstance(job, dict) and (job.get("id") == spec["id"] or job.get("shell") == spec["shell"])


def _ensure_locked(jobs_file: Path, required, retired, rescheduled=()) -> list[str]:
    raw = None
    if jobs_file.exists():
        try:
            raw = json.loads(jobs_file.read_text())
        except ValueError:
            # Never overwrite a file we can't read: it may hold every job.
            logger.error("cron registry: %s is not valid JSON; leaving it alone", jobs_file)
            return []
    jobs = raw if isinstance(raw, list) else (raw or {}).get("jobs", [])
    if not isinstance(jobs, list):
        logger.error("cron registry: %s has no job list; leaving it alone", jobs_file)
        return []
    changed = []
    for spec in retired:
        if any(_matches(j, spec) for j in jobs):
            jobs = [j for j in jobs if not _matches(j, spec)]
            changed.append(f"removed {spec['name']}")
    for spec in rescheduled:
        for j in jobs:
            sched = j.get("schedule") if isinstance(j, dict) and j.get("shell") == spec["shell"] else None
            if isinstance(sched, dict) and sched.get("kind") == "cron" \
                    and " ".join(str(sched.get("expr", "")).split()) == spec["from"]:
                sched["expr"] = spec["to"]
                changed.append(f"rescheduled {spec['name']}")
    for job in required:
        if any(_matches(j, job) for j in jobs):
            continue
        jobs.append(dict(job))
        changed.append(f"added {job['name']}")
    if not changed:
        return []
    if isinstance(raw, dict):
        raw["jobs"] = jobs
        out = raw
    else:
        out = jobs
    tmp = jobs_file.with_suffix(jobs_file.suffix + ".tmp")
    tmp.write_text(json.dumps(out, indent=2))
    tmp.replace(jobs_file)
    logger.info("cron registry: %s", ", ".join(changed))
    return changed
