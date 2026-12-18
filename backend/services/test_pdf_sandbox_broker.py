#!/usr/bin/env python3
"""The PDF child runs as its own uid with no network, via a root broker (HUD-75).

`python backend/services/test_pdf_sandbox_broker.py`. No database, no network.

Pinned here:
  * the broker's command line: a sandbox uid (never root or daniel), no
    groups, no_new_privs, no capabilities, a new network namespace, and
    RLIMIT_FSIZE 0 / small NOFILE / small NPROC / no cores, before the child's
    own interpreter; built without root, so it is checked everywhere;
  * the broker accepts the sandbox's own files and nothing else, and passes
    no environment on;
  * the fallback (same-uid child) is chosen only when the broker is absent,
    never on Fly, and a missing broker on Fly is an error, not a fallback;
  * the protocol end to end: a real broker on a temporary socket, with the
    privilege steps swapped out so it runs unprivileged, parses the fixture
    to the same result as the local child, refuses a bomb and too many pages
    with the same errors, and kills an overrunning child;
  * as root on Linux (the Docker check in the PR), the real command line:
    the probe reports the sandbox uid, no network and the limits.
"""

import importlib.util
import json
import os
import shutil
import sys
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from backend.services import pdf_sandbox as ps  # noqa: E402
from backend.services import test_pdf_sandbox as base  # noqa: E402


def _load(name, rel):
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, rel))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


broker = _load("pdf_sandbox_broker", "scripts/pdf-sandbox-broker.py")
checker = _load("pdf_sandbox_check", "scripts/pdf-sandbox-check.py")
broker.log = lambda msg: None

failures: list[str] = []


def check(name, cond, detail=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {name}" + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


class env:
    """Set (or with None, unset) environment variables for a block."""

    def __init__(self, **values):
        self.values = values
        self.saved = {}

    def __enter__(self):
        for k, v in self.values.items():
            self.saved[k] = os.environ.get(k)
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def __exit__(self, *exc):
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


# --- the command line ---------------------------------------------------------

def test_command_drops_uid_groups_caps_and_network():
    uid = broker.UID_BASE + 1
    cmd = broker.build_command(uid, "/stage/backend/services/pdf_sandbox.py", '{"mode": "parse"}',
                               root_python="/py-root", child_python="/py-child")
    check("cmd: starts in the namespace init, run by the root interpreter",
          cmd[:5] == ["/py-root", "-I", "-S", "-c", broker.NS_INIT], cmd[:5])
    default = broker.build_command(uid, "/x.py", "{}")
    check("cmd: by default the root interpreter is root's own python, not the app's venv",
          default[0] == broker.ROOT_PYTHON == "/usr/local/bin/python3", default[0])
    for flag in ("CLONE_NEWNET", "CLONE_NEWIPC", "CLONE_NEWNS", "CLONE_NEWPID"):
        check(f"cmd: the init enters {flag}", flag in broker.NS_INIT)
    check("cmd: a fresh /proc with hidepid=invisible", 'b"hidepid=invisible"' in broker.NS_INIT
          and 'b"/proc"' in broker.NS_INIT)
    check("cmd: the mount is made private first", "0x4000 | 0x40000" in broker.NS_INIT)
    check("cmd: a failed mount fails closed", "os._exit(70)" in broker.NS_INIT
          and "os._exit(71)" in broker.NS_INIT)
    check("cmd: init dies with the broker's child (PDEATHSIG)",
          "libc.prctl(1, signal.SIGKILL" in broker.NS_INIT)
    check("cmd: the shim hands the pipes to the child alone", "let_go_of_pipes()" in broker.NS_INIT)
    i = cmd.index(broker.SETPRIV)
    j = cmd.index(broker.PRLIMIT)
    k = cmd.index("/py-child")
    check("cmd: shim, then setpriv, then prlimit, then the child", 4 < i < j < k, (i, j, k))
    priv = cmd[i:j]
    for flag in (f"--reuid={uid}", f"--regid={uid}", "--clear-groups", "--no-new-privs",
                 "--inh-caps=-all", "--bounding-set=-all"):
        check(f"cmd: setpriv {flag}", flag in priv, priv)
    lim = cmd[j:k]
    for flag in ("--fsize=0:0", "--core=0:0",
                 f"--as={broker.MAX_MEMORY_BYTES}:{broker.MAX_MEMORY_BYTES}",
                 f"--cpu={broker.MAX_CPU_SECONDS}:{broker.MAX_CPU_SECONDS + 5}",
                 f"--nofile={broker.MAX_OPEN_FILES}:{broker.MAX_OPEN_FILES}",
                 f"--nproc={broker.MAX_PROCESSES}:{broker.MAX_PROCESSES}"):
        check(f"cmd: prlimit {flag}", flag in lim, lim)
    check("cmd: the memory and CPU ceilings are the sandbox's defaults",
          broker.MAX_MEMORY_BYTES == ps.DEFAULT_LIMITS.memory_bytes
          and broker.MAX_CPU_SECONDS == ps.DEFAULT_LIMITS.cpu_seconds)
    check("cmd: NOFILE is small", broker.MAX_OPEN_FILES <= 64)
    check("cmd: NPROC is small", broker.MAX_PROCESSES <= 4)
    check("cmd: the child is isolated python on the staged script with the spec",
          cmd[k:] == ["/py-child", "-I", "-B", "/stage/backend/services/pdf_sandbox.py",
                      '{"mode": "parse"}'], cmd[k:])
    check("cmd: no shell anywhere", not any(c in ("sh", "bash", "/bin/sh", "-lc") for c in cmd))


def test_command_refuses_any_other_uid():
    for uid in (0, 1000, broker.UID_BASE - 1, broker.UID_BASE + broker.SLOTS, 200_007, "199900"):
        try:
            broker.build_command(uid, "/x.py", "{}")
            check(f"cmd: uid {uid!r} refused", False)
        except ValueError:
            check(f"cmd: uid {uid!r} refused", True)
    check("slots: below the per-person Claude range",
          broker.UID_BASE + broker.SLOTS <= 200_000)
    check("slots: at least the sandbox's own concurrency", broker.SLOTS >= ps._MAX_CONCURRENT)


def test_broker_child_gets_no_environment():
    with env(DATABASE_URL="postgresql://secret", ANTHROPIC_API_KEY="sk-ant-secret",
             PDF_SANDBOX_TEST_SECRET="s3cret", LD_LIBRARY_PATH="/home/daniel/lib",
             PYTHONPATH="/data/FullDNA"):
        e = broker.child_env()
    check("broker env: no secrets", not any("secret" in v for v in e.values()), e)
    check("broker env: only the basics, no loader or python path",
          set(e) == {"PATH", "PYTHONIOENCODING", "LANG"}, e)


def test_exit_status_and_sweep():
    check("exit: 128 + SIGKILL is -9", broker.exit_status(137) == -9)
    check("exit: 128 + SIGXCPU is -24", broker.exit_status(152) == -24)
    check("exit: plain codes pass through", [broker.exit_status(c) for c in (0, 1, 70, 86)]
          == [0, 1, 70, 86])
    check("exit: a real negative passes through", broker.exit_status(-9) == -9)
    cmd = broker.sweep_command(broker.UID_BASE + 2)
    check("sweep: root's python, isolated, no site",
          cmd[:5] == [broker.ROOT_PYTHON, "-I", "-S", "-c", broker.SWEEP], cmd[:5])
    check("sweep: becomes the slot uid before kill(-1)",
          broker.SWEEP.index("os.setresuid(uid, uid, uid)") < broker.SWEEP.index("os.kill(-1")
          and "os.setgroups([])" in broker.SWEEP, broker.SWEEP)
    check("sweep: the slot's uid", cmd[-1] == str(broker.UID_BASE + 2))
    for uid in (0, 1000, broker.UID_BASE + broker.SLOTS):
        try:
            broker.sweep_command(uid)
            check(f"sweep: uid {uid} refused", False)
        except ValueError:
            check(f"sweep: uid {uid} refused", True)


def test_broker_accepts_only_the_sandbox_files():
    check("code: the broker's list is pdf_sandbox's list",
          broker.CODE_FILES == frozenset(ps.CHILD_CODE_FILES),
          (sorted(broker.CODE_FILES), ps.CHILD_CODE_FILES))
    check("code: the child script is in it", broker.CHILD_SCRIPT in broker.CODE_FILES)
    good = {"op": "run", "spec": json.dumps({"mode": "parse", "wall_seconds": 45}),
            "code": {rel: "" for rel in broker.CODE_FILES}}
    spec, wall, code = broker.validate_request(good)
    check("request: a good one passes", spec == good["spec"] and code == good["code"])
    check("request: the broker's own deadline is past the parent's", 45 < wall <= broker.MAX_WALL_SECONDS)

    def refused(label, req):
        try:
            broker.validate_request(req)
            check(f"request: {label} refused", False)
        except (ValueError, TypeError):
            check(f"request: {label} refused", True)

    refused("an extra file", {**good, "code": {**good["code"], "../../etc/cron.d/x": ""}})
    refused("a path outside the list", {**good, "code": {**{k: "" for k in list(broker.CODE_FILES)[1:]},
                                                         "/etc/passwd": ""}})
    refused("a missing file", {**good, "code": {k: "" for k in list(broker.CODE_FILES)[1:]}})
    refused("binary code", {**good, "code": {**good["code"], broker.CHILD_SCRIPT: 5}})
    refused("too much code", {**good, "code": {**good["code"],
                                                broker.CHILD_SCRIPT: "x" * (broker.MAX_CODE_BYTES + 1)}})
    refused("an unknown op", {**good, "op": "status"})
    refused("a spec that isn't an object", {**good, "spec": "[1]"})
    refused("an oversized spec", {**good, "spec": json.dumps({"x": "y" * 5000})})


def test_staged_code_is_root_style_read_only():
    tmp = tempfile.mkdtemp()
    saved = broker.STAGE_ROOT
    broker.STAGE_ROOT = broker.Path(tmp) / "stage"
    try:
        stage = broker.stage_code({rel: f"# {rel}\n" for rel in broker.CODE_FILES})
        modes = {rel: oct(os.stat(stage / rel).st_mode & 0o777) for rel in broker.CODE_FILES}
        check("stage: files are 0644", set(modes.values()) == {"0o644"}, modes)
        check("stage: the run's directory is 0755", oct(os.stat(stage).st_mode & 0o777) == "0o755")
        check("stage: the root is 0711", oct(os.stat(broker.STAGE_ROOT).st_mode & 0o777) == "0o711")
        check("stage: content written", (stage / broker.CHILD_SCRIPT).read_text()
              == f"# {broker.CHILD_SCRIPT}\n")
    finally:
        broker.STAGE_ROOT = saved
        shutil.rmtree(tmp, ignore_errors=True)


# --- which path is chosen -----------------------------------------------------

def test_fallback_only_when_the_broker_is_absent():
    tmp = tempfile.mkdtemp(prefix="pdfb", dir="/tmp")
    sock = os.path.join(tmp, "broker.sock")
    saved = ps.BROKER_SOCKET
    ps.BROKER_SOCKET = sock
    try:
        with env(PDF_SANDBOX_MODE=None, FLY_APP_NAME=None):
            check("mode: no socket, not on Fly -> local", ps.sandbox_mode() == "local")
            open(sock, "w").close()
            check("mode: the socket exists -> broker", ps.sandbox_mode() == "broker")
            os.unlink(sock)
        with env(PDF_SANDBOX_MODE=None, FLY_APP_NAME="autome-app"):
            check("mode: on Fly with no socket -> still broker", ps.sandbox_mode() == "broker")
            _, err, _ = base._timed(ps.parse(open(base.FIXTURE, "rb").read(), base.TEST_LIMITS))
            check("mode: on Fly with no broker, a parse is an error, not a fallback",
                  isinstance(err, ps.PdfSandboxError), repr(err))
            _, err, _ = base._timed(ps.parse_imaging(base.many_pages_pdf(1), base.TEST_LIMITS))
            check("mode: ...the imaging parse too", isinstance(err, ps.PdfSandboxError), repr(err))
        with env(PDF_SANDBOX_MODE="local", FLY_APP_NAME="autome-app"):
            check("mode: on Fly, PDF_SANDBOX_MODE=local is ignored", ps.sandbox_mode() == "broker")
        with env(PDF_SANDBOX_MODE="local", FLY_APP_NAME=None):
            open(sock, "w").close()
            check("mode: off Fly, PDF_SANDBOX_MODE=local forces local", ps.sandbox_mode() == "local")
            os.unlink(sock)
        with env(PDF_SANDBOX_MODE="broker", FLY_APP_NAME=None):
            check("mode: PDF_SANDBOX_MODE=broker forces the broker", ps.sandbox_mode() == "broker")
    finally:
        ps.BROKER_SOCKET = saved
        shutil.rmtree(tmp, ignore_errors=True)


def test_startup_line_says_which():
    import logging
    records = []

    class H(logging.Handler):
        def emit(self, r):
            records.append(r)
    h = H()
    ps.logger.addHandler(h)
    old_level = ps.logger.level
    ps.logger.setLevel(logging.INFO)
    try:
        with env(PDF_SANDBOX_MODE="local"):
            ps.log_mode()
        with env(PDF_SANDBOX_MODE="broker"):
            ps.log_mode()
    finally:
        ps.logger.removeHandler(h)
        ps.logger.setLevel(old_level)
    check("startup: local is a warning naming the same uid",
          records and records[0].levelname == "WARNING"
          and "own uid" in records[0].getMessage(), [r.getMessage() for r in records])
    check("startup: broker is an info line naming the broker",
          len(records) > 1 and records[1].levelname == "INFO"
          and "broker" in records[1].getMessage(), [r.getMessage() for r in records])


# --- the protocol, end to end, unprivileged ------------------------------------

class _Broker:
    """A real broker on a temporary socket. With unprivileged=True the
    namespace, uid and limit steps are swapped for the plain child, so the
    fd passing, staging, supervision and replies run anywhere."""

    def __init__(self, unprivileged=True):
        self.tmp = tempfile.mkdtemp(prefix="pdfb", dir="/tmp")
        # Traversable by the sandbox uid, for the real spawn as root.
        os.chmod(self.tmp, 0o711)
        self.sock = os.path.join(self.tmp, "b.sock")
        self.unprivileged = unprivileged
        self.saved = (broker.STAGE_ROOT, broker.build_command, ps.BROKER_SOCKET)
        self.commands = []

    def __enter__(self):
        broker.STAGE_ROOT = broker.Path(self.tmp) / "stage"
        real = self.saved[1]

        def build(uid, script, spec, **kw):
            cmd = real(uid, script, spec, child_python=sys.executable)
            self.commands.append((uid, cmd))
            if self.unprivileged:
                return cmd[cmd.index(sys.executable, 5):]
            return cmd
        broker.build_command = build
        self.sweeps = []
        self.saved_sweep = broker.sweep_uid
        if self.unprivileged:
            broker.sweep_uid = self.sweeps.append
        self.server = broker.bind_server(broker.Server, self.sock, broker.Handler,
                                         os.getuid(), os.getgid())
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        ps.BROKER_SOCKET = self.sock
        self.env = env(PDF_SANDBOX_MODE="broker")
        self.env.__enter__()
        return self

    def __exit__(self, *exc):
        self.env.__exit__()
        self.server.shutdown()
        self.server.server_close()
        broker.STAGE_ROOT, broker.build_command, ps.BROKER_SOCKET = self.saved
        broker.sweep_uid = self.saved_sweep
        shutil.rmtree(self.tmp, ignore_errors=True)


def test_broker_round_trip_matches_the_local_child():
    data = open(base.FIXTURE, "rb").read()
    with env(PDF_SANDBOX_MODE="local"):
        local, err, _ = base._timed(ps.parse(data, base.TEST_LIMITS))
    check("round trip: the local child parses", err is None, repr(err))
    with _Broker() as b:
        got, err, secs = base._timed(ps.parse(data, base.TEST_LIMITS))
        check("round trip: the broker's child parses", err is None, repr(err))
        check("round trip: the same result", got == local)
        check("round trip: the broker built the command for a sandbox uid",
              b.commands and broker.UID_BASE <= b.commands[0][0] < broker.UID_BASE + broker.SLOTS,
              b.commands)
        pages, err, _ = base._timed(ps.render(data, 2, base.TEST_LIMITS))
        check("round trip: render through the broker", err is None and len(pages) >= 1, repr(err))
        left = os.listdir(broker.Path(b.tmp) / "stage")
        check("round trip: staged code removed after each run", left == [], left)
        check("round trip: each slot's uid swept before it was given back",
              len(b.sweeps) == 2 and all(broker.UID_BASE <= u < broker.UID_BASE + broker.SLOTS
                                         for u in b.sweeps), b.sweeps)
        check("round trip: every slot given back", sorted(broker._free_slots) == list(range(broker.SLOTS)),
              broker._free_slots)


def test_broker_refusals_are_the_same_errors():
    with _Broker():
        _, err, secs = base._timed(ps.parse(base.bomb_pdf(1024), base.TEST_LIMITS))
        check("broker: a bomb is too complex", isinstance(err, ps.PdfTooComplex), repr(err))
        check("broker: refused in under 10 s", secs < 10, f"{secs:.1f}s")
        _, err, _ = base._timed(ps.parse(base.many_pages_pdf(31), base.TEST_LIMITS))
        check("broker: 31 pages refused with the count", isinstance(err, ps.PdfRefused)
              and getattr(err, "pages", None) == 31, repr(err))
        _, err, _ = base._timed(ps.parse(b"%PDF-1.4\nnot a pdf\n", base.TEST_LIMITS))
        check("broker: junk is a parse failure", isinstance(err, ps.PdfParseFailed), repr(err))
        tight = ps.Limits(memory_bytes=8 * 1024 ** 3, cpu_seconds=1, wall_seconds=1.0)
        _, err, secs = base._timed(ps.parse(base.bomb_pdf(1024), tight))
        check("broker: an overrun is killed", isinstance(err, ps.PdfTooComplex) and secs < 4,
              (repr(err), f"{secs:.1f}s"))
        time.sleep(0.3)
        check("broker: the killed child's slot is back",
              sorted(broker._free_slots) == list(range(broker.SLOTS)), broker._free_slots)


def test_broker_busy_is_sandbox_busy():
    with _Broker():
        taken = list(broker._free_slots)
        broker._free_slots.clear()
        try:
            _, err, _ = base._timed(ps.parse(base.many_pages_pdf(1), base.TEST_LIMITS))
        finally:
            broker._free_slots.extend(taken)
        check("broker: no free uid -> PdfSandboxBusy", isinstance(err, ps.PdfSandboxBusy), repr(err))


# --- the real thing: root on Linux ---------------------------------------------

def test_real_spawn_as_root_on_linux():
    if not (sys.platform.startswith("linux") and os.geteuid() == 0
            and os.access(broker.SETPRIV, os.X_OK) and os.access(broker.PRLIMIT, os.X_OK)):
        print("  --   real spawn: runs only as root on Linux (the Docker check); "
              "the command line is pinned above")
        return
    with _Broker(unprivileged=False) as b:
        result = checker.run_probe(b.sock, {"connect": [["1.1.1.1", 443], ["127.0.0.1", 1]],
                                            "read": ["/proc/1/environ", "/etc/shadow"]})
        print("       probe:", json.dumps(result, sort_keys=True))
        found = checker.problems(result)
        check("real spawn: the probe finds nothing wrong", not found, found)
        check("real spawn: no routes at all", result.get("routes") == 0, result.get("routes"))
        check("real spawn: sees no other process", result.get("other_pids") == [],
              result.get("other_pids"))
        check("real spawn: no eth0", "eth0" not in (result.get("interfaces") or []),
              result.get("interfaces"))
        check("real spawn: the internet and loopback unreachable",
              set((result.get("connect") or {}).values()) == {"ENETUNREACH"}, result.get("connect"))
        check("real spawn: the sandbox uid", broker.UID_BASE <= result.get("uid", -1)
              < broker.UID_BASE + broker.SLOTS, result.get("uid"))
        # And a real parse, through the real command line.
        got, err, _ = base._timed(ps.parse(open(base.FIXTURE, "rb").read(), base.TEST_LIMITS))
        check("real spawn: the fixture parses as the sandbox uid",
              err is None and bool(got and got.get("biomarkers")), repr(err))
        _, err, _ = base._timed(ps.parse(base.bomb_pdf(1024), base.TEST_LIMITS))
        check("real spawn: a bomb is too complex", isinstance(err, ps.PdfTooComplex), repr(err))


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
