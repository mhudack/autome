#!/usr/bin/env python3
"""Work a restart would kill is counted on /health, and dead runs heal (HUD-305).

On Oct 19 2026 a deploy restarted the machine under a DNA insights run at
91%. Insights are written only at the end, so the person had none, and the
run's row said 'generating' until someone noticed; another had sat at 2% for
nine days. Pins:
  * background_work counts while work runs, and stops counting when it ends,
    however it ends;
  * an insights run and an upload worker are both counted while they run;
  * /health says whether any is running, and nothing more;
  * heal_stale_runs offers every going run to heal_stale_run;
  * the startup sweep waits past RUN_STALE_SECONDS, so it never heals a run
    that is still alive.

`python backend/services/test_background_work.py`. No database.
"""

import contextlib
import signal
import inspect
import os
import subprocess
import sys
import tempfile
import threading
import time
import types
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
# Never the real /data/run/jobs: a job running there would make "not busy" fail.
os.environ["PROD_JOBS_DIR"] = tempfile.mkdtemp(prefix="prodjobs-")
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

try:
    import sentry_sdk  # noqa: F401
except ImportError:  # pragma: no cover
    fake = types.ModuleType("sentry_sdk")
    fake.init = lambda *a, **k: None
    sys.modules["sentry_sdk"] = fake
    for name in ("sentry_sdk.integrations", "sentry_sdk.integrations.fastapi",
                 "sentry_sdk.integrations.starlette", "sentry_sdk.integrations.logging"):
        mod = types.ModuleType(name)
        for attr in ("FastApiIntegration", "StarletteIntegration", "LoggingIntegration"):
            setattr(mod, attr, lambda *a, **k: None)
        sys.modules[name] = mod

from backend.services import background_work as bw  # noqa: E402

failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


def test_counter():
    check("starts at zero for every kind", bw.snapshot() == {"dna_import": 0, "dna_insights": 0}, bw.snapshot())
    with bw.running("dna_insights"):
        with bw.running("dna_insights"):
            check("counts nested work", bw.snapshot()["dna_insights"] == 2, bw.snapshot())
    check("back to zero after", bw.snapshot()["dna_insights"] == 0, bw.snapshot())
    try:
        with bw.running("dna_import"):
            raise RuntimeError("boom")
    except RuntimeError:
        pass
    check("work that raises stops counting", bw.snapshot()["dna_import"] == 0, bw.snapshot())
    try:
        with bw.running("nope"):
            pass
        check("an unknown kind is refused", False)
    except ValueError:
        check("an unknown kind is refused", True)


def test_insights_run_counted():
    from backend.services import dna_insights
    seen = []
    real = dna_insights._generate
    dna_insights._generate = lambda uid: seen.append((uid, bw.snapshot()["dna_insights"]))
    try:
        t = threading.Thread(target=dna_insights._generate_counted, args=(7,))
        t.start()
        t.join(5)
    finally:
        dna_insights._generate = real
    check("an insights run is counted while it runs", seen == [(7, 1)], seen)
    check("and not after", bw.snapshot()["dna_insights"] == 0, bw.snapshot())
    src = inspect.getsource(dna_insights.start_generation)
    check("the generation's pool workers run in a copy of the job's context",
          "submit_inheriting(pool, process_chunk" in inspect.getsource(dna_insights) and "pool.submit(process_chunk" not in inspect.getsource(dna_insights))
    check("start_generation's thread runs the counted wrapper",
          "spawn(_generate_counted" in src and "spawn(_generate," not in src)


def test_upload_worker_counted():
    from backend.services import dna_notify
    seen = []
    real_watch, real_check = dna_notify.watch, dna_notify.check
    dna_notify.watch = lambda job_id, conn=None: None
    dna_notify.check = lambda user_id, job_finished=False: None
    try:
        @dna_notify.watched
        def worker(job_id, file_path, user_id):
            seen.append(bw.snapshot()["dna_import"])

        @dna_notify.watched
        def broken(job_id, file_path, user_id):
            raise RuntimeError("import failed")

        real_note = dna_notify.note_failure
        dna_notify.note_failure = lambda job_id, stage: None
        worker("j", "/x", 1)
        try:
            broken("j", "/x", 1)
        except RuntimeError:
            pass
        dna_notify.note_failure = real_note
    finally:
        dna_notify.watch, dna_notify.check = real_watch, real_check
    check("an upload worker is counted while it runs", seen == [1], seen)
    check("and not after, even when it raised", bw.snapshot()["dna_import"] == 0, bw.snapshot())


def test_genome_computer_import_counted():
    from backend.routers import genome_connect
    seen = []
    real = genome_connect._import
    genome_connect._import = lambda uid, env, force: seen.append(bw.snapshot()["dna_import"])
    try:
        genome_connect.start_import(5, "test")
        for t in threading.enumerate():
            if t.name == "gc-import-5":
                t.join(5)
    finally:
        genome_connect._import = real
    check("a Genome Computer download and import is counted while it runs", seen == [1], seen)
    check("and not after", bw.snapshot()["dna_import"] == 0, bw.snapshot())


def test_health_says_busy():
    from backend import main
    h = main.health()
    check("/health says not busy when nothing runs", h.get("background_busy") is False, h.get("background_busy"))
    with bw.running("dna_insights"):
        busy = main.health()["background_busy"]
    check("and busy while an insights run is going", busy is True, busy)
    check("only a yes or no: no counts on a public endpoint", "background" not in main.health())


class FakeConn:
    def __init__(self, rows):
        self.rows = rows

    def execute(self, q, params=None):
        self.q = q
        return types.SimpleNamespace(fetchall=lambda: self.rows)


def test_heal_stale_runs():
    from backend.services import dna_insights
    offered = []
    real = dna_insights.heal_stale_run
    dna_insights.heal_stale_run = lambda conn, uid: offered.append(uid) or uid == 79
    try:
        conn = FakeConn([{"user_id": 59}, {"user_id": 79}])
        n = dna_insights.heal_stale_runs(conn)
    finally:
        dna_insights.heal_stale_run = real
    check("every going run is offered to heal_stale_run", offered == [59, 79], offered)
    check("and the count is the ones it healed", n == 1, n)
    check("it reads generating and pending runs", "'generating', 'pending'" in conn.q, conn.q)


def test_startup_sweep_waits_past_the_window():
    from backend import main
    src = inspect.getsource(main.heal_dead_insights_runs)
    check("the startup sweep sleeps RUN_STALE_SECONDS plus a margin before healing",
          "asyncio.sleep(RUN_STALE_SECONDS + 60)" in src, src[:200])
    check("and calls heal_stale_runs", "heal_stale_runs" in src and "heal(conn)" in inspect.getsource(main._heal_runs_pass))


def _wait_for_exec(pid: int, marker: bytes, timeout: float = 10.0) -> None:
    """Return once the process's command line holds `marker`. Without /proc
    (not Linux) there is nothing to read and nothing to wait for."""
    cmdline = Path(f"/proc/{pid}/cmdline")
    if not Path("/proc/self").exists():
        return
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if marker in cmdline.read_bytes():
                return
        except OSError:
            pass
        time.sleep(0.01)
    raise AssertionError(f"pid {pid} never exec'd a command line naming {marker!r}")


@contextlib.contextmanager
def _live_process(marker: str):
    """A live process whose command line names `marker`, as a real job's does.

    Popen returns before the child's exec has finished. Until then its
    /proc/<pid>/cmdline is this test's own or empty, neither of which names
    the marker, and under a loaded suite detached_jobs() read it in that gap
    and ship.sh's gate failed on it (HUD-483). So this yields only once the
    command line names the marker. It runs in its own process group, which
    is killed whole on the way out, so the sleep doesn't outlive the test.
    """
    proc = subprocess.Popen(["bash", "-c", "sleep 30; :", marker], start_new_session=True)
    try:
        _wait_for_exec(proc.pid, marker.encode())
        yield proc
    finally:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait()


def test_detached_jobs():
    from backend import main
    with tempfile.TemporaryDirectory() as d:
        jobs = Path(d)
        check("no jobs directory: none", bw.detached_jobs(jobs / "missing") == 0)
        check("empty directory: none", bw.detached_jobs(jobs) == 0)
        with _live_process("prod-job.sh") as wrapper:
            (jobs / "alive.pid").write_text(str(wrapper.pid))
            (jobs / "reused.pid").write_text(str(os.getpid()))
            check("a live prod-job.sh pid counts; a live pid that is some other process (a reused number) does not",
                  bw.detached_jobs(jobs) == 1, bw.detached_jobs(jobs))
            (jobs / "reused.pid").unlink()
            dead = subprocess.Popen(["true"])
            dead.wait()
            (jobs / "dead.pid").write_text(str(dead.pid))
            (jobs / "junk.pid").write_text("not a pid")
            (jobs / "zero.pid").write_text("0")
            (jobs / "note.txt").write_text(str(os.getpid()))
            check("stale, junk, zero and non-.pid files are ignored", bw.detached_jobs(jobs) == 1)
            real = bw.JOBS_DIR
            bw.JOBS_DIR = jobs
            try:
                busy = main.health()["background_busy"]
                (jobs / "alive.pid").unlink()
                idle = main.health()["background_busy"]
            finally:
                bw.JOBS_DIR = real
        check("/health says busy while a detached job's pid is alive", busy is True, busy)
        check("and idle once only stale pids remain", idle is False, idle)


def test_life_insights_run_counted():
    with tempfile.TemporaryDirectory() as d:
        jobs = Path(d)
        with _live_process("backend.services.life_insights") as run:
            (jobs / "life-insights-3.pid").write_text(str(run.pid))
            check("a live life insights run counts", bw.detached_jobs(jobs) == 1, bw.detached_jobs(jobs))
        check("and stops counting once it is gone", bw.detached_jobs(jobs) == 0)
        with bw.register_process("life-insights-9", jobs_dir=jobs):
            check("register_process writes this process's pid while it runs",
                  (jobs / "life-insights-9.pid").read_text() == str(os.getpid()))
        check("and removes the file on exit", not (jobs / "life-insights-9.pid").exists())
        try:
            with bw.register_process("life-insights-9", jobs_dir=jobs):
                raise RuntimeError("boom")
        except RuntimeError:
            pass
        check("even when the run raised", not (jobs / "life-insights-9.pid").exists())
        (jobs / "afile").write_text("x")
        ran = []
        with bw.register_process("x", jobs_dir=jobs / "afile" / "g"):
            ran.append(1)
        check("an unwritable directory never fails the run", ran == [1])
        with bw.register_process("life-insights-4", jobs_dir=jobs):
            (jobs / "life-insights-4.pid").write_text("999999")  # a second run took over
        check("a run leaves a file that is no longer its own",
              (jobs / "life-insights-4.pid").read_text() == "999999")
    import ast
    from backend.services import life_insights
    tree = ast.parse(inspect.getsource(life_insights))
    inside = [n for w in ast.walk(tree) if isinstance(w, ast.With)
              and any(isinstance(i.context_expr, ast.Call) and getattr(i.context_expr.func, "id", "") == "register_process"
                      for i in w.items)
              for n in ast.walk(w) if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "_generate"]
    check("the detached entry point runs _generate inside register_process", bool(inside))


def test_heal_stale_life_runs():
    from backend.services import life_insights
    offered = []
    real = life_insights.heal_stale_run
    life_insights.heal_stale_run = lambda conn, uid: offered.append(uid) or uid == 2
    try:
        conn = FakeConn([{"user_id": 1}, {"user_id": 2}])
        n = life_insights.heal_stale_runs(conn)
    finally:
        life_insights.heal_stale_run = real
    check("every going life run is offered to heal_stale_run", offered == [1, 2], offered)
    check("and the count is the ones it healed", n == 1, n)
    check("it reads life_insights_runs", "life_insights_runs" in conn.q, conn.q)
    from backend import main
    check("the startup sweep calls it", "heal_life_runs" in inspect.getsource(main.heal_dead_insights_runs))


def test_principals_carried_by_threads():
    from concurrent.futures import ThreadPoolExecutor
    from backend.services import account_data as AD, db_context as C, dna_insights as DI
    got = {}

    def note(key):
        got[key] = C._principal.get()
    with C.as_user(11):
        t = C.spawn_inheriting(note, "heartbeat")
        t.join(5)
        with ThreadPoolExecutor(max_workers=1) as pool:
            C.submit_inheriting(pool, note, "worker").result(5)
        t = C.spawn(note, "fresh")
        t.join(5)
    check("T1: a job's heartbeat keeps the job's person", isinstance(got["heartbeat"], C.Person) and got["heartbeat"].user_id == 11, got)
    check("T2: a job's pool worker keeps the job's person", isinstance(got["worker"], C.Person) and got["worker"].user_id == 11, got)
    check("spawn starts with no principal", got["fresh"] is None, got)
    t = AD.in_background(lambda: note("export"), as_user_id=5)
    t.join(5)
    check("T3: the export thread runs as its person", isinstance(got["export"], C.Person) and got["export"].user_id == 5, got)
    seen = {}
    from types import SimpleNamespace
    from backend import database as DB

    class FakeConn:
        def execute(self, *a, **k):
            return SimpleNamespace(fetchone=lambda: {"user_id": "9"})
        def commit(self):
            pass
        def close(self):
            pass
    saved = (DB.get_db_connection, DI.heal_stale_run, DI._generate_counted)
    DB.get_db_connection, DI.heal_stale_run = (lambda: FakeConn()), (lambda *a: None)
    DI._generate_counted = lambda uid: seen.update(p=C._principal.get(), uid=uid)
    try:
        check("the claim succeeds", DI.start_generation("9") is True)
        for _ in range(100):
            if seen:
                break
            import time
            time.sleep(0.02)
    finally:
        DB.get_db_connection, DI.heal_stale_run, DI._generate_counted = saved
    check("T4: the insight thread runs as its person", isinstance(seen.get("p"), C.Person) and seen["p"].user_id == 9, seen)


def test_generation_after_a_reconcile_has_a_principal():
    from backend.services import pipeline_versions as PV
    src = inspect.getsource(PV.reconcile_all_in_background)
    check("each regeneration a reconcile starts is claimed as that person", "with db_context.as_user(int(uid)):" in src and "start_generation(str(uid))" in src)


def test_stats_sql_is_built_at_call_time():
    from backend.routers import stats as ST
    from backend.services import db_context as C
    saved = dict(C._config)
    try:
        C._config["mode"] = "shadow"
        shadow = ST._core_counts_sql()
        C._config["mode"] = "bound"
        bound = ST._core_counts_sql()
    finally:
        C._config.update(saved)
    check("the counts read the matview in shadow and the own view once bound",
          "_own" not in shadow and "user_clinvar_variants_own" in bound)


def test_kick_runs_one_dispatcher():
    import logging
    import time
    from backend.services.mail import outbox as O, dispatcher as DP
    stats = {"now": 0, "peak": 0, "runs": 0}
    errors = []

    def slow_dispatch():
        stats["now"] += 1
        stats["peak"] = max(stats["peak"], stats["now"])
        stats["runs"] += 1
        time.sleep(0.05)
        stats["now"] -= 1

    class H(logging.Handler):
        def emit(self, record):
            errors.append(record.getMessage())
    handler = H(logging.ERROR)
    O.logger.addHandler(handler)
    saved_env, saved_dispatch = os.environ.get("EMAIL_KICK"), DP.dispatch
    os.environ["EMAIL_KICK"] = "1"
    DP.dispatch = slow_dispatch
    try:
        O.kick_after_commit()
        O.kick_after_commit()
        O.kick_after_commit()
        for _ in range(100):
            if not O._kick_running:
                break
            time.sleep(0.02)
    finally:
        DP.dispatch = saved_dispatch
        O.logger.removeHandler(handler)
        if saved_env is None:
            os.environ.pop("EMAIL_KICK", None)
        else:
            os.environ["EMAIL_KICK"] = saved_env
    check("a kick starts cleanly, with no error logged", not errors, errors[:2])
    check("one dispatcher at a time", stats["peak"] == 1 and stats["runs"] >= 1, stats)


def test_prod_job_script():
    script = os.path.join(ROOT, "scripts", "prod-job.sh")
    with tempfile.TemporaryDirectory() as d:
        env = dict(os.environ, PROD_JOBS_DIR=d)
        f = Path(d) / "sleeper.pid"
        p = subprocess.Popen([script, "sleeper", "sleep", "30"], env=env)
        try:
            for _ in range(100):
                if f.exists():
                    break
                time.sleep(0.05)
            check("it registers a pid file while the command runs", f.exists())
            check("which counts as busy", bw.detached_jobs(Path(d)) == 1)
            again = subprocess.run([script, "sleeper", "true"], env=env, capture_output=True)
            check("the same name twice is refused, and the first stays registered",
                  again.returncode == 75 and f.exists(), again.returncode)
            child = subprocess.run(["pgrep", "-P", str(p.pid)], capture_output=True, text=True).stdout.split()
        finally:
            p.terminate()
            p.wait(10)
        check("it removes the pid file when killed", not f.exists())
        time.sleep(0.2)
        left = [c for c in child if os.path.exists(f"/proc/{c}")]
        check("(it found the command to look for)", bool(child))
        check("and kills the command, not just itself", not left, left)
        r = subprocess.run([script, "failing", "sh", "-c", "exit 7"], env=env)
        check("it passes the command's exit status through and cleans up",
              r.returncode == 7 and not (Path(d) / "failing.pid").exists(), r.returncode)
        r = subprocess.run([script, "../evil", "true"], env=env, capture_output=True)
        check("a name that could escape the directory is refused", r.returncode == 64, r.returncode)
        r = subprocess.run([script, "onlyname"], env=env, capture_output=True)
        check("a missing command is refused", r.returncode == 64, r.returncode)


def _run():
    for t in (test_principals_carried_by_threads, test_kick_runs_one_dispatcher, test_generation_after_a_reconcile_has_a_principal, test_stats_sql_is_built_at_call_time, test_counter, test_insights_run_counted, test_upload_worker_counted, test_genome_computer_import_counted,
              test_health_says_busy, test_detached_jobs, test_prod_job_script,
              test_heal_stale_runs, test_life_insights_run_counted, test_heal_stale_life_runs, test_startup_sweep_waits_past_the_window):
        print(t.__name__)
        try:
            t()
        except Exception as e:  # noqa: BLE001
            check(f"{t.__name__} ran to the end", False, f"{type(e).__name__}: {e}")
    print(f"\n{'FAILED: ' + ', '.join(failures) if failures else 'all passed'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', 'scripts'))
    import testprereq
    testprereq.skip_unless(*('/proc',))
    sys.exit(_run())
