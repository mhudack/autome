"""Email a person when their DNA upload has finished processing, or failed (HUD-302).

"Finished" is the whole pipeline for one uploaded genome: the import, the
annotation and PRS stages, and the insights run that is the last of them
(`dna_insights._generate`). The stages are separate jobs, so none of them
sends. Each calls `check`/`evaluate` when it ends and one decision is made
here: is the upload's pipeline over, and how?

* The mark is on the upload job (`upload_jobs.notify_from`, m221), set when
  the upload's worker starts. A reanalysis, a PRS panel expansion or an
  operator re-run starts no worker, so it has no mark and sends nothing.
  Jobs from before m221 have none either: no backfill.
* Only a person's newest upload counts; registering a new one closes the
  older ones.
* An insights run belongs to the upload when it started after the mark.
* Success and failure each claim their column with one UPDATE and enqueue in
  the same transaction, with a dedupe key per upload (`dna_ready:<job>`,
  `dna_failed:<job>`), so a race or a retry sends one. A failed upload that is
  re-run to success still owes the success email, so a failure leaves the mark
  open; only success, a cancel, a newer upload or nothing-to-analyze close it.
* The email carries nothing about the genome (kinds.py). The operator alert
  carries the user id, the job id, the stage and a short error line that has
  passed the diary's health guard.
"""

from __future__ import annotations

import functools
import logging
from typing import NamedTuple, Optional

logger = logging.getLogger(__name__)

WAIT, READY, FAILED, CLOSE = "wait", "ready", "failed", "close"
ERROR_MAX = 160
# A failed upload stays eligible for the success email while it is re-run
# (the person is told not to upload again). After this long a finished run is
# an operator's reanalysis, not the recovery of that upload, and sends nothing.
FAILED_GRACE_DAYS = 7


class Decision(NamedTuple):
    action: str
    stage: Optional[str] = None


def decide(job_status: Optional[str], failed_stage: Optional[str], run_status: Optional[str],
           run_error: Optional[str], run_ours: bool, job_finished: bool = False,
           failed_days: Optional[float] = None) -> Decision:
    """What an upload's pipeline has come to. Pure: the tests drive it directly.

    `run_ours` is whether the insights run started after the upload did.
    `failed_days` is how long ago the failure email went, if it did.
    `job_finished` is true only when the upload's worker has just returned:
    a missing run then means none was started (an array kept beside a whole
    genome), where from an insights run's end it means nothing."""
    if job_status == "failed":
        return Decision(FAILED, "import")
    if failed_stage:
        return Decision(FAILED, failed_stage)
    if job_status != "completed":
        return Decision(WAIT)
    if not run_ours:
        return Decision(CLOSE) if job_finished else Decision(WAIT)
    if run_status in ("generating", "pending"):
        return Decision(WAIT)
    if run_status == "complete":
        if failed_days is not None and failed_days > FAILED_GRACE_DAYS:
            return Decision(CLOSE)
        return Decision(READY)
    if run_status == "failed":
        # A cancel is the person's own doing (dna_insights._generate).
        if (run_error or "").startswith("Cancelled"):
            return Decision(CLOSE)
        return Decision(FAILED, "insights")
    return Decision(WAIT)


class Event(NamedTuple):
    kind: str            # "dna_ready" | "dna_failed"
    user_id: int
    job_id: str
    stage: Optional[str] = None
    error: Optional[str] = None


def _safe_error(text: Optional[str]) -> str:
    """One short line for the operator alert, or a stand-in if the health
    guard would refuse it. Exception text can name what was being read."""
    t = " ".join((text or "").split())[:ERROR_MAX]
    if not t:
        return "(no message)"
    try:
        from .agent_guard import AgentWriteRefused, check_health
        check_health(t, strict=True)
    except AgentWriteRefused:
        return "(withheld: looked like health data)"
    except Exception:  # noqa: BLE001
        return "(withheld)"
    return t


def watch(job_id: str, conn=None) -> None:
    """Mark an upload as owing an email, and close the person's older marks.
    Idempotent: a retried job keeps its first mark. Never raises."""
    from ..database import get_db_context
    try:
        def go(c):
            # A retry of a job is a new attempt: its earlier stage failure is
            # over, but the mark and any email already sent stay.
            row = c.execute("UPDATE upload_jobs SET notify_from = COALESCE(notify_from, CURRENT_TIMESTAMP), "
                            "notify_failed_stage = NULL WHERE id = ? RETURNING user_id", [job_id]).fetchone()
            if row:
                c.execute("UPDATE upload_jobs SET notify_closed_at = CURRENT_TIMESTAMP "
                          "WHERE user_id = ? AND id <> ? AND notify_from IS NOT NULL "
                          "AND notify_closed_at IS NULL AND notify_ready_at IS NULL",
                          [row["user_id"], job_id])
            c.commit()
        if conn is not None:
            go(conn)
        else:
            with get_db_context() as c:
                go(c)
    except Exception:  # noqa: BLE001 — an upload must not fail for want of an email
        logger.warning("dna_notify: could not mark %s", job_id, exc_info=True)


def note_failure(job_id: Optional[str], stage: str) -> None:
    """A stage ended the pipeline without failing the job (the QC gate)."""
    if not job_id:
        return
    from ..database import get_db_context
    try:
        with get_db_context() as c:
            c.execute("UPDATE upload_jobs SET notify_failed_stage = COALESCE(notify_failed_stage, ?) "
                      "WHERE id = ? AND notify_from IS NOT NULL", [stage, job_id])
            c.commit()
    except Exception:  # noqa: BLE001
        logger.warning("dna_notify: could not note %s failure", stage, exc_info=True)


def evaluate(conn, user_id, *, job_finished: bool = False) -> list[Event]:
    """Decide for the person's open upload, and queue its email in the
    caller's transaction. The caller commits, then passes the result to
    `after_commit`. Returns what was queued.

    All of it runs under a savepoint: the caller is often the insights run
    writing its own completion, and on Postgres one failed statement here
    (a missing column before m221, say) would abort that transaction and
    lose the run."""
    conn.execute("SAVEPOINT dna_notify_eval")
    try:
        events = _evaluate(conn, user_id, job_finished)
        conn.execute("RELEASE SAVEPOINT dna_notify_eval")
        return events
    except Exception:  # noqa: BLE001
        conn.execute("ROLLBACK TO SAVEPOINT dna_notify_eval")
        conn.execute("RELEASE SAVEPOINT dna_notify_eval")
        logger.exception("dna_notify: could not evaluate user %s", user_id)
        return []


def _evaluate(conn, user_id, job_finished: bool) -> list[Event]:
    uid = int(user_id)
    row = conn.execute("""
        SELECT j.id, j.status, j.error_code, j.notify_failed_stage, j.notify_failed_at,
               r.status AS run_status, r.error_message AS run_error,
               COALESCE(r.started_at >= j.notify_from, FALSE) AS run_ours,
               EXTRACT(EPOCH FROM (CURRENT_TIMESTAMP - j.notify_failed_at)) / 86400.0 AS failed_days
        FROM upload_jobs j
        LEFT JOIN dna_insights_runs r ON r.user_id = j.user_id
        WHERE j.user_id = ? AND j.notify_from IS NOT NULL
          AND j.notify_closed_at IS NULL AND j.notify_ready_at IS NULL
        ORDER BY j.notify_from DESC LIMIT 1
    """, [uid]).fetchone()
    if not row:
        return []
    d = decide(row["status"], row["notify_failed_stage"], row["run_status"], row["run_error"],
               bool(row["run_ours"]), job_finished,
               float(row["failed_days"]) if row["failed_days"] is not None else None)
    job_id = row["id"]
    if d.action == WAIT:
        return []
    if d.action == CLOSE:
        conn.execute("UPDATE upload_jobs SET notify_closed_at = CURRENT_TIMESTAMP WHERE id = ?", [job_id])
        return []
    if d.action == FAILED and row["notify_failed_at"]:
        return []
    kind, column = ("dna_ready", "notify_ready_at") if d.action == READY else ("dna_failed", "notify_failed_at")
    error = (row["error_code"] if d.stage == "import" else row["run_error"]) if d.action == FAILED else None
    conn.execute("SAVEPOINT dna_notify")
    try:
        claimed = conn.execute(
            f"UPDATE upload_jobs SET {column} = CURRENT_TIMESTAMP WHERE id = ? AND {column} IS NULL "
            "RETURNING id", [job_id]).fetchone()
        if not claimed:
            conn.execute("RELEASE SAVEPOINT dna_notify")
            return []
        person = conn.execute("SELECT email FROM users WHERE id = ?", [uid]).fetchone()
        if person and person["email"]:
            from .mail.outbox import enqueue
            enqueue(conn, kind, person["email"], dedupe_key=f"{kind}:{job_id}", user_id=uid)
        conn.execute("RELEASE SAVEPOINT dna_notify")
    except Exception:  # noqa: BLE001 — never take the pipeline's own status write with it
        conn.execute("ROLLBACK TO SAVEPOINT dna_notify")
        logger.exception("dna_notify: %s not queued for job %s", kind, job_id)
        return []
    return [Event(kind, uid, job_id, d.stage, error if d.action == FAILED else None)]


def after_commit(events: list[Event]) -> None:
    """Wake the dispatcher and, for a failure, tell the operators. Never raises."""
    if not events:
        return
    try:
        from .mail.outbox import kick_after_commit
        kick_after_commit()
    except Exception:  # noqa: BLE001
        pass
    for e in events:
        if e.kind == "dna_failed":
            try:
                from .account_data import alert_operators
                alert_operators(
                    f"DNA processing failed for user {e.user_id}, upload {e.job_id}, "
                    f"stage {e.stage}: {_safe_error(e.error)}",
                    title="DNA processing failed")
            except Exception:  # noqa: BLE001
                logger.error("dna_notify: ALERT could not be sent for upload %s", e.job_id)


def check(user_id, *, job_finished: bool = False) -> None:
    """Evaluate on a connection of its own. For the stages that end without a
    transaction to join. Never raises."""
    try:
        from ..database import get_db_context
        with get_db_context() as conn:
            events = evaluate(conn, user_id, job_finished=job_finished)
            conn.commit()
        after_commit(events)
    except Exception:  # noqa: BLE001
        logger.warning("dna_notify: check failed for user %s", user_id, exc_info=True)


def email_pending(conn, user_id) -> bool:
    """Whether this person is waiting on an email: an upload of theirs is
    marked, hasn't had its success email, and its insights run is going.
    Drives the "we'll email you" line on the DNA page, which a reanalysis
    must not show."""
    uid = int(user_id)
    try:
        row = conn.execute("""
            SELECT 1 FROM upload_jobs j
            JOIN dna_insights_runs r ON r.user_id = j.user_id
            WHERE j.user_id = ? AND j.notify_from IS NOT NULL AND j.notify_closed_at IS NULL
              AND j.notify_ready_at IS NULL AND r.started_at >= j.notify_from
              AND (j.notify_failed_at IS NULL
                   OR j.notify_failed_at > CURRENT_TIMESTAMP - INTERVAL '7 days')
              AND r.status IN ('generating', 'pending')
            LIMIT 1""", [uid]).fetchone()
        return bool(row)
    except Exception:  # noqa: BLE001
        return False


def watched(worker):
    """Wrap an upload worker `(job_id, file_path, user_id, ...)`: mark the
    job when it starts, and decide when it returns, whichever way it ends.
    The worker's stages need no other hook."""
    @functools.wraps(worker)
    def inner(job_id, file_path, user_id, *a, **kw):
        from .background_work import running
        watch(job_id)
        try:
            # Counted on /health, so a ship waits for it (HUD-305).
            with running("dna_import"):
                return worker(job_id, file_path, user_id, *a, **kw)
        except BaseException:
            note_failure(job_id, "import")
            raise
        finally:
            check(user_id, job_finished=True)
    return inner
