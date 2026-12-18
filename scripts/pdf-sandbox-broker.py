#!/usr/bin/env python3
"""Starts the PDF sandbox child as a uid of its own, with no network (HUD-75).

backend/services/pdf_sandbox.py reads untrusted PDFs (blood tests, imaging
reports) in a fresh `python -I -B` child with memory, CPU and time limits. Run
as uvicorn's own uid (daniel), a pdfium memory-corruption exploit in that
child could read /proc/<uvicorn>/environ (DATABASE_URL, API keys), the Claude
credentials and the GitHub token on the volume, and reach Postgres. So the
child runs here instead:

  * as uid 199900 + slot: a uid nothing else uses, one per concurrent child so
    two children can't ptrace each other; no supplementary groups; any
    process left on that uid is killed before the slot is used again;
  * in new network, IPC, mount and PID namespaces: no interface but a
    loopback that is down, so nothing is reachable, Postgres included; a
    /proc of its own, mounted hidepid=invisible, so it sees no other process
    and no other process's command line; and empty read-only tmpfs over
    /tmp, /var/tmp and /dev/shm, so it can create nothing there and reach no
    unix socket anyone left there (HUD-102, L2);
  * with no_new_privs and every capability dropped from the bounding set;
  * with RLIMIT_FSIZE 0 (no file writes), a small RLIMIT_NOFILE, no core
    dumps, RLIMIT_AS and RLIMIT_CPU ceilings from this file (the request's
    own limits can only be lower), and a small RLIMIT_NPROC, which the child
    lowers to 0 itself once its watchdog thread is up (a thread counts);
  * with an environment built from nothing: this process runs as root with
    every fly secret in its environment, and none of it is passed on.

What root runs is root's (HUD-75 security review). The broker is started as
`/usr/local/bin/python3 -I` on a root-owned copy of this file under
/usr/local/lib/fulldna (the image's /app is daniel's), imports only the
standard library, and refuses to start if its interpreter, this file, any
directory on sys.path, setpriv or prlimit, or any directory above them, is
owned by anyone but root or writable by anyone else. The one interpreter it
runs as root, for the namespace step, is the same root-owned one. Only
daniel's uid may connect (SO_PEERCRED, beside a 0600 socket in a root-owned
0755 directory), at most MAX_CONNECTIONS at once, with RECV_TIMEOUT_S to send
a request of at most MAX_REQUEST_BYTES.

This file runs from the image, the app from the volume checkout. A reload
that changes CODE_FILES or grows the child's code past MAX_CODE_BYTES makes
every PDF a 503 until the next `fly deploy`, so server-reload.sh refuses a
ref whose brokers differ from the image's, and /health reports both copies'
hashes (HUD-102, M2).

Switching uid and creating a network namespace need root, and uvicorn runs as
daniel, so this is a small root process (started by start.sh) that uvicorn
asks over a unix socket only daniel can open. It builds every command line
itself; the caller supplies the PDF's pipes, the child's spec and the child's
code, never arguments, paths or a uid.

Why the caller sends the code: the child must run what uvicorn runs (the
volume checkout, under --reload), but that checkout is closed to other uids
(start.sh strips world access under /data) and the child's uid must not be
able to read it, since .git/config holds a token. Nor may root read files
there on daniel's behalf, which would let a symlink turn this into a way to
read root-only files. Daniel reading its own files and handing over the text
gives nobody anything: the child's uid is less privileged than daniel's.
The text is written to a root-owned, read-only copy under STAGE_ROOT for the
one run and removed after.

Protocol, one child per connection:

  1. The caller sends one byte, b"F", carrying three file descriptors
     (SCM_RIGHTS): the read end of the child's stdin pipe and the write ends
     of its stdout and stderr pipes. Then one line of JSON:
         {"op": "run", "spec": "<the child's spec json>",
          "code": {"backend/services/pdf_sandbox.py": "...", ...}}
  2. The broker replies {"ok": true} once the child is running, or
     {"ok": false, "error": "busy" | "bad_request" | "spawn_failed"}.
  3. The caller writes the PDF to the child's stdin and reads its stdout and
     stderr directly; the broker never sees either.
  4. The broker replies {"ok": true, "exit": <returncode>} when the child
     exits (negative for a signal, as in subprocess). If the caller closes or
     half-closes the connection first, the child is killed. The child is also
     killed past the spec's wall_seconds plus a margin, whatever the caller
     does.
"""

from __future__ import annotations

import json
import os
import select
import shutil
import socket
import socketserver
import stat
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

SOCKET_PATH = os.getenv("PDF_SANDBOX_SOCKET", "/run/pdf-sandbox/broker.sock")
SOCKET_OWNER = os.getenv("PDF_SANDBOX_OWNER", "autome")
STAGE_ROOT = Path(os.getenv("PDF_SANDBOX_STAGE", "/run/pdf-sandbox-code"))
# Runs as the sandbox uid, never as root, so it may be the app's own venv.
CHILD_PYTHON = os.getenv("PDF_SANDBOX_PYTHON", "/app/.venv/bin/python3")
# Runs as root (the namespace step and the slot sweep): root's own python.
ROOT_PYTHON = "/usr/local/bin/python3"
SETPRIV = "/usr/bin/setpriv"
PRLIMIT = "/usr/bin/prlimit"

# Below the per-person Claude range (200000 + user_id, claude-tenant-broker.py).
UID_BASE = 199_900
SLOTS = 4                       # pdf_sandbox runs at most 2 at once

MAX_OPEN_FILES = 64
# Room for the interpreter plus the watchdog thread; the child drops it to 0.
MAX_PROCESSES = 4
# Ceilings for the child, whatever its spec says (pdf_sandbox.Limits' defaults).
MAX_MEMORY_BYTES = 1536 * 1024 * 1024
MAX_CPU_SECONDS = 40
MAX_SPEC_BYTES = 4096
# The child's four files are about 100 KB today.
MAX_REQUEST_BYTES = 512 * 1024
MAX_CODE_BYTES = MAX_REQUEST_BYTES - MAX_SPEC_BYTES - 1024
MAX_CONNECTIONS = 8
MAX_WALL_SECONDS = 120.0
WALL_MARGIN_SECONDS = 5.0

# The only files a request may supply. Kept equal to pdf_sandbox's
# CHILD_CODE_FILES by backend/services/test_pdf_sandbox_broker.py.
CODE_FILES = frozenset({
    "backend/services/pdf_sandbox.py",
    "pipeline/__init__.py",
    "pipeline/blood_test_parser.py",
    "pipeline/imaging_report_parser.py",
})
CHILD_SCRIPT = "backend/services/pdf_sandbox.py"

# Run as root by ROOT_PYTHON (-I -S), with the rest of the command line as
# argv. It enters new network, IPC, mount and PID namespaces and forks the
# namespace's init, which makes the mount private, mounts a fresh /proc with
# hidepid=invisible and empty read-only tmpfs over SHARED_TMP_DIRS, and forks
# the child that execs setpriv. init dies with this process
# (PR_SET_PDEATHSIG), and the kernel kills everything in the namespace when
# init dies, so killing the pid the broker holds kills it all. A parent that
# died before prctl() would never send that signal, so init then checks a
# pipe only the parent holds open: EOF means the parent is gone, and init
# exits (HUD-102, L1). A child killed by a signal comes back as exit 128 +
# signal, decoded by exit_status(). Only the child holds the PDF's pipes.
SHARED_TMP_DIRS = ("/tmp", "/var/tmp", "/dev/shm")
NS_INIT = r"""
import ctypes, os, select, signal, sys
def leave(status):
    if os.WIFSIGNALED(status):
        os._exit(128 + os.WTERMSIG(status))
    os._exit(os.WEXITSTATUS(status) if os.WIFEXITED(status) else 1)
def let_go_of_pipes():
    null = os.open("/dev/null", os.O_RDWR)
    for fd in (0, 1, 2):
        os.dup2(null, fd)
    os.close(null)
libc = ctypes.CDLL(None, use_errno=True)
libc.mount.argtypes = [ctypes.c_char_p] * 3 + [ctypes.c_ulong, ctypes.c_char_p]
libc.prctl.argtypes = [ctypes.c_int] + [ctypes.c_ulong] * 4
os.unshare(os.CLONE_NEWNET | os.CLONE_NEWIPC | os.CLONE_NEWNS | os.CLONE_NEWPID)
alive_r, alive_w = os.pipe()
init = os.fork()
if init:
    os.close(alive_r)
    let_go_of_pipes()
    leave(os.waitpid(init, 0)[1])
os.close(alive_w)
libc.prctl(1, signal.SIGKILL, 0, 0, 0)                  # PR_SET_PDEATHSIG
if select.select([alive_r], [], [], 0)[0]:             # EOF: the parent already died
    os._exit(69)
os.close(alive_r)
if libc.mount(None, b"/", None, 0x4000 | 0x40000, None) != 0:            # MS_REC|MS_PRIVATE
    os._exit(70)
if libc.mount(b"proc", b"/proc", b"proc", 2 | 4 | 8, b"hidepid=invisible") != 0:  # nosuid,nodev,noexec
    os._exit(71)
for d in __TMP_DIRS__:                                  # ro,nosuid,nodev,noexec
    if os.path.isdir(d) and libc.mount(b"tmpfs", d.encode(), b"tmpfs", 1 | 2 | 4 | 8,
                                       b"mode=0555,size=4k") != 0:
        os._exit(72)
child = os.fork()
if child == 0:
    os.execv(sys.argv[1], sys.argv[1:])
let_go_of_pipes()
while True:
    pid, status = os.waitpid(-1, 0)
    if pid == child:
        leave(status)
"""

# Run as root by ROOT_PYTHON: become the slot's uid and kill every process
# that uid has, in any namespace (kill(-1) spares only init and the caller).
NS_INIT = NS_INIT.replace("__TMP_DIRS__", repr(SHARED_TMP_DIRS))

SWEEP = r"""
import os, signal, sys
uid = int(sys.argv[1])
os.setgroups([])
os.setresgid(uid, uid, uid)
os.setresuid(uid, uid, uid)
try:
    os.kill(-1, signal.SIGKILL)
except ProcessLookupError:
    pass
"""

_free_slots = list(range(SLOTS))
_slots_lock = threading.Lock()


def log(msg: str) -> None:
    emit("pdf-broker", msg)


# ─── guard: begin ──────────────────────────────────────────────────────
# Identical in claude-tenant-broker.py and pdf-sandbox-broker.py (HUD-75);
# scripts/test_broker_hardening.py fails if the two copies differ. Standard
# library only: this runs as root, so nothing it imports may be writable by
# anyone else.

# A request must arrive in full within this many seconds, counted from the
# connection, not per read: a sender trickling a byte at a time can't hold a
# connection for longer (HUD-102, L3).
RECV_TIMEOUT_S = 10.0
# Root-owned, group daniel, 0750: logs daniel can read but not replace.
LOG_DIR = os.getenv("BROKER_LOG_DIR", "/data/broker-logs")

# How long a log line may live. The tenant log names user ids, so this is a
# promise to anyone who deletes their account: it is the privacy policy's
# server-log period (HUD-60 sets it; 30 days is the proposal, HUD-104). Change
# it and the policy together. Rotation happens here, in the broker that holds
# the file, never through an external logrotate that follows paths (HUD-102).
LOG_RETENTION_DAYS = 30
# The live file is closed into a segment at this size or age, whichever is
# first. A non-empty file found at startup is closed at once and dated by its
# first line, since it may span any length of time (the log before HUD-102
# did): a first line that can't be read dates it to the epoch, and it goes.
LOG_SEGMENT_BYTES = 5 * 1024 * 1024
LOG_SEGMENT_SECONDS = 24 * 3600
# Closed segments kept, at most: this many bytes and this many files, the
# newest first.
LOG_MAX_CLOSED_BYTES = 3 * LOG_SEGMENT_BYTES
LOG_MAX_SEGMENTS = 64
# Age and pruning are checked on every write and on this timer, so a quiet
# log is still pruned.
LOG_CHECK_SECONDS = 3600


class RequestRefused(Exception):
    """Refused before it was read in full: `reason` goes back to the caller."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def untrusted(path: str, root_uid: int = 0) -> list:
    """Why root shouldn't execute or import `path`: it, anything it links
    to, and every directory above each must be owned by root and writable by
    no one else. Empty when it is safe."""
    problems, seen, todo = [], set(), [os.path.abspath(path)]
    while todo:
        p = todo.pop()
        if p in seen:
            continue
        seen.add(p)
        try:
            st = os.lstat(p)
        except OSError as e:
            problems.append(f"{p}: {e.strerror}")
            continue
        if st.st_uid != root_uid:
            problems.append(f"{p}: owned by uid {st.st_uid}")
        if stat.S_ISLNK(st.st_mode):
            todo.append(os.path.normpath(os.path.join(os.path.dirname(p), os.readlink(p))))
        elif st.st_mode & 0o022:
            problems.append(f"{p}: writable by group or others")
        parent = os.path.dirname(p)
        if parent != p:
            todo.append(parent)
    return problems


def startup_problems(extra=(), root_uid: int = 0) -> list:
    """Everything root is about to run from: this interpreter, this script,
    every directory on sys.path, and `extra` (binaries it execs)."""
    paths = [sys.executable, os.path.abspath(__file__), *extra]
    paths += [p for p in sys.path if p and os.path.exists(p)]
    out = [] if sys.flags.isolated else ["not started with python -I"]
    for p in paths:
        out += untrusted(p, root_uid)
    return out


def peer_uid(conn):
    """The uid at the other end of a unix socket, or None if unknown."""
    import struct
    try:
        if hasattr(socket, "SO_PEERCRED"):            # Linux
            size = struct.calcsize("3i")
            _, uid, _ = struct.unpack("3i", conn.getsockopt(socket.SOL_SOCKET,
                                                            socket.SO_PEERCRED, size))
            return uid
        if hasattr(socket, "LOCAL_PEERCRED"):         # macOS (development)
            raw = conn.getsockopt(0, socket.LOCAL_PEERCRED, 76)
            return struct.unpack_from("II", raw)[1]
    except OSError:
        pass
    return None


def recv_line(conn, max_bytes: int, deadline: float, take=None) -> bytearray:
    """One newline-terminated request, all of it by `deadline` (monotonic).
    `take(n)` is asked before each chunk is kept; False refuses the request
    as "capacity". Returns the line without copying it."""
    buf = bytearray()
    while True:
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("request not received in time")
        conn.settimeout(left)
        chunk = conn.recv(1 << 16)
        if not chunk:
            raise ValueError("request ended early")
        if take is not None and not take(len(chunk)):
            raise RequestRefused("capacity")
        end = chunk.find(b"\n")
        buf += chunk if end < 0 else chunk[:end + 1]
        if len(buf) > max_bytes + 1:
            raise ValueError("request too large")
        if end >= 0:
            return buf


def prepare_socket_dir(sock_path: str, dir_uid: int = 0, dir_gid: int = 0) -> None:
    """The socket's directory, owned by root and 0755, so nobody else can put
    a symlink where root is about to chown and chmod. Anything else found
    there (a daniel-owned directory from an older broker, a symlink) is
    removed first."""
    d = os.path.dirname(sock_path)
    try:
        st = os.lstat(d)
    except FileNotFoundError:
        st = None
    if st is not None and (not stat.S_ISDIR(st.st_mode) or st.st_uid != dir_uid
                           or st.st_mode & 0o022):
        if stat.S_ISDIR(st.st_mode):
            shutil.rmtree(d)
        else:
            os.unlink(d)
    os.makedirs(d, mode=0o755, exist_ok=True)
    os.chown(d, dir_uid, dir_gid, follow_symlinks=False)
    os.chmod(d, 0o755)
    try:
        os.unlink(sock_path)
    except FileNotFoundError:
        pass


def bind_server(server_cls, sock_path: str, handler, owner_uid: int, owner_gid: int):
    """Bind with a umask that leaves the socket 0600 from the start, then
    give it to its one caller."""
    old = os.umask(0o177)
    try:
        server = server_cls(sock_path, handler)
    finally:
        os.umask(old)
    os.chown(sock_path, owner_uid, owner_gid, follow_symlinks=False)
    os.chmod(sock_path, 0o600)
    server.allowed_uid = owner_uid
    return server


class GuardedServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    """Only `allowed_uid` may talk to it (SO_PEERCRED, beside the socket's
    0600), and at most `max_connections` at once; one more is sent
    `full_reply` and closed."""
    daemon_threads = True
    max_connections = 8
    full_reply = b'{"ok": false, "error": "busy"}\n'
    allowed_uid = None          # None refuses everyone

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self._conn_slots = threading.BoundedSemaphore(self.max_connections)

    def verify_request(self, request, client_address):
        uid = peer_uid(request)
        if self.allowed_uid is None or uid != self.allowed_uid:
            log(f"refused a connection from uid {uid}")
            return False
        return True

    def process_request(self, request, client_address):
        if not self._conn_slots.acquire(blocking=False):
            try:
                request.sendall(self.full_reply)
            except OSError:
                pass
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._conn_slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._conn_slots.release()


def _log_dir_fd(log_dir: str = None, root_uid: int = 0) -> int:
    """LOG_DIR, opened without following a link at its last step, and
    refused unless it is root's and writable by no one else."""
    log_dir = log_dir or LOG_DIR
    parent, leaf = os.path.split(os.path.abspath(log_dir))
    pfd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        dfd = os.open(leaf, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
                      dir_fd=pfd)
    finally:
        os.close(pfd)
    st = os.fstat(dfd)
    if st.st_uid != root_uid or st.st_mode & 0o022:
        os.close(dfd)
        raise PermissionError(f"{log_dir} is not root's alone")
    return dfd


def open_log(name: str, group_gid: int, log_dir: str = None, root_uid: int = 0) -> int:
    """An append-only log file descriptor in LOG_DIR, which start.sh makes
    root-owned at boot. Opened through directory descriptors with
    O_NOFOLLOW, and refused unless the directory is root's and the file is a
    plain root-owned file with one link: /data is daniel's, so a symlink or
    a hard link there must not turn root's log writes into writes elsewhere."""
    dfd = _log_dir_fd(log_dir, root_uid)
    try:
        fd = os.open(name, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW
                     | os.O_NONBLOCK | os.O_CLOEXEC, 0o640, dir_fd=dfd)
    finally:
        os.close(dfd)
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode) or st.st_uid != root_uid or st.st_nlink != 1:
        os.close(fd)
        raise PermissionError(f"{name} in {log_dir or LOG_DIR} is not a plain root-owned file")
    os.set_blocking(fd, True)
    if root_uid == 0:
        os.fchown(fd, 0, group_gid)
    os.fchmod(fd, 0o640)
    return fd


class LogFile:
    """The broker's own log, rotated and pruned in-process (HUD-102).

    Writes go to `fd` (stderr, once log_to_file has moved it here). The live
    file is renamed to `<name>.<UTC stamp>` when it reaches LOG_SEGMENT_BYTES
    or LOG_SEGMENT_SECONDS, and a fresh one opened with open_log's checks.
    Closed segments go once their last write is old enough that no line in
    them can be older than LOG_RETENTION_DAYS by the time the next check
    runs, or once they pass LOG_MAX_CLOSED_BYTES / LOG_MAX_SEGMENTS. Every
    rename and unlink is relative to a directory descriptor that open_log's
    checks passed; nothing follows a link, and the directory is root's alone,
    so nothing else can have put an entry there."""

    def __init__(self, name: str, group_gid: int, *, fd: int = 2, log_dir: str = None,
                 root_uid: int = 0, now=time.time):
        self.name, self.gid, self.fd = name, group_gid, fd
        self.log_dir, self.root_uid, self.now = log_dir, root_uid, now
        self.lock = threading.RLock()
        self.opened = now()

    def _install(self, new_fd: int) -> None:
        os.dup2(new_fd, self.fd)
        os.close(new_fd)
        self.opened = self.now()

    def open(self) -> None:
        """Point fd at the live file, closing a non-empty one found there."""
        with self.lock:
            new_fd = open_log(self.name, self.gid, self.log_dir, self.root_uid)
            if os.fstat(new_fd).st_size:
                os.close(new_fd)
                self._date_by_first_line(self._rotate())
                new_fd = open_log(self.name, self.gid, self.log_dir, self.root_uid)
            self._install(new_fd)
            self.prune()

    def _date_by_first_line(self, seg: str) -> None:
        """Set a segment's mtime to its first line's time, so pruning goes
        by its oldest line. Lines start "[<tag> YYYY-MM-DD HH:MM:SS]"."""
        dfd = _log_dir_fd(self.log_dir, self.root_uid)
        try:
            when = 0.0
            fd = os.open(seg, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                         dir_fd=dfd)
            try:
                if stat.S_ISREG(os.fstat(fd).st_mode):
                    head = os.read(fd, 256).decode("utf-8", "replace")
                    if head.startswith("[") and "]" in head:
                        stamp = head[1:head.index("]")].split(" ", 1)[-1]
                        try:
                            when = time.mktime(time.strptime(stamp, "%Y-%m-%d %H:%M:%S"))
                        except (ValueError, OverflowError):
                            when = 0.0
            finally:
                os.close(fd)
            os.utime(seg, (when, when), dir_fd=dfd, follow_symlinks=False)
        finally:
            os.close(dfd)

    def _rotate(self) -> str:
        dfd = _log_dir_fd(self.log_dir, self.root_uid)
        try:
            base = f"{self.name}.{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime(self.now()))}"
            seg, n = base, 0
            while True:
                try:
                    os.stat(seg, dir_fd=dfd, follow_symlinks=False)
                except FileNotFoundError:
                    break
                n += 1
                seg = f"{base}-{n}"
            os.rename(self.name, seg, src_dir_fd=dfd, dst_dir_fd=dfd)
            return seg
        finally:
            os.close(dfd)

    def rotate_if_due(self) -> bool:
        with self.lock:
            try:
                st = os.fstat(self.fd)
            except OSError:
                return False
            try:
                dfd = _log_dir_fd(self.log_dir, self.root_uid)
                try:
                    live = os.stat(self.name, dir_fd=dfd, follow_symlinks=False)
                except FileNotFoundError:
                    live = None
                finally:
                    os.close(dfd)
                if live is None or (live.st_dev, live.st_ino) != (st.st_dev, st.st_ino):
                    # fd isn't the live file (a rotation whose reopen failed
                    # left it on the segment): reopen, and leave whatever is
                    # at the name alone if open_log refuses it.
                    self._install(open_log(self.name, self.gid, self.log_dir, self.root_uid))
                    return True
                if not st.st_size or (st.st_size < LOG_SEGMENT_BYTES
                                      and self.now() - self.opened < LOG_SEGMENT_SECONDS):
                    return False
                self._rotate()
                self._install(open_log(self.name, self.gid, self.log_dir, self.root_uid))
            except OSError as e:
                os.write(self.fd, f"log rotation failed: {e}\n".encode())
                return False
            return True

    def segments(self) -> list:
        """(name, mtime, size) of each closed segment, newest first."""
        dfd = _log_dir_fd(self.log_dir, self.root_uid)
        try:
            out = []
            for entry in os.listdir(dfd):
                if not entry.startswith(self.name + "."):
                    continue
                st = os.stat(entry, dir_fd=dfd, follow_symlinks=False)
                if stat.S_ISREG(st.st_mode):
                    out.append((entry, st.st_mtime, st.st_size))
            return sorted(out, key=lambda s: s[1], reverse=True)
        finally:
            os.close(dfd)

    def prune(self) -> list:
        """Drop closed segments past retention or past the caps; the names."""
        with self.lock:
            # A line in a segment was written at most LOG_SEGMENT_SECONDS plus
            # one check before the segment's last write; it goes by the check
            # after this one at the latest.
            keep_after = self.now() - (LOG_RETENTION_DAYS * 86400
                                       - LOG_SEGMENT_SECONDS - 2 * LOG_CHECK_SECONDS)
            dropped, total = [], 0
            try:
                segs = self.segments()
                dfd = _log_dir_fd(self.log_dir, self.root_uid)
            except OSError:
                return dropped
            try:
                for i, (entry, mtime, size) in enumerate(segs):
                    total += size
                    if (mtime < keep_after or total > LOG_MAX_CLOSED_BYTES
                            or i >= LOG_MAX_SEGMENTS):
                        try:
                            os.unlink(entry, dir_fd=dfd)
                            dropped.append(entry)
                        except OSError:
                            pass
            finally:
                os.close(dfd)
            return dropped

    def write(self, line: str) -> None:
        with self.lock:
            self.rotate_if_due()
            try:
                os.write(self.fd, line.encode("utf-8", "replace"))
            except OSError:
                pass

    def keep(self) -> None:
        """The timer: rotate and prune a log nobody is writing to."""
        while True:
            time.sleep(LOG_CHECK_SECONDS)
            try:
                self.rotate_if_due()
                self.prune()
            except Exception:
                pass


_log_file = None


def emit(tag: str, msg: str) -> None:
    """One log line, to the rotated log once log_to_file has opened it."""
    line = f"[{tag} {time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}\n"
    if _log_file is not None:
        _log_file.write(line)
    else:
        sys.stderr.write(line)
        sys.stderr.flush()


def log_to_file(name: str, group_gid: int) -> None:
    """Send stderr (where log() writes) to the log file; if it can't be
    opened safely, stay on stderr, which reaches the Fly logs."""
    global _log_file
    lf = LogFile(name, group_gid)
    try:
        lf.open()
    except OSError as e:
        log(f"logging to stderr: {e}")
        return
    _log_file = lf
    threading.Thread(target=lf.keep, daemon=True, name="log-keeper").start()
# ─── guard: end ────────────────────────────────────────────────────────


def uid_for_slot(slot) -> int:
    if not isinstance(slot, int) or isinstance(slot, bool) or not 0 <= slot < SLOTS:
        raise ValueError("bad slot")
    return UID_BASE + slot


def build_command(uid: int, script: str, spec: str, *, root_python: str = None,
                  child_python: str = None) -> list:
    """The command line for one child. Pure, so tests can read it without root.

    ROOT_PYTHON -I -S NS_INIT (namespaces, /proc, init) -> setpriv (uid,
    groups, caps, no_new_privs) -> prlimit (files, processes, writes, cores,
    memory, CPU) -> python -I -B pdf_sandbox.py, as the sandbox uid."""
    if not isinstance(uid, int) or isinstance(uid, bool) or not UID_BASE <= uid < UID_BASE + SLOTS:
        raise ValueError("uid out of the sandbox range")
    return [
        root_python or ROOT_PYTHON, "-I", "-S", "-c", NS_INIT,
        SETPRIV,
        f"--reuid={uid}", f"--regid={uid}", "--clear-groups",
        "--no-new-privs", "--inh-caps=-all", "--bounding-set=-all",
        "--",
        PRLIMIT,
        f"--nofile={MAX_OPEN_FILES}:{MAX_OPEN_FILES}",
        f"--nproc={MAX_PROCESSES}:{MAX_PROCESSES}",
        "--fsize=0:0",
        "--core=0:0",
        f"--as={MAX_MEMORY_BYTES}:{MAX_MEMORY_BYTES}",
        f"--cpu={MAX_CPU_SECONDS}:{MAX_CPU_SECONDS + 5}",
        "--",
        child_python or CHILD_PYTHON, "-I", "-B", script, spec,
    ]


def sweep_command(uid: int, *, root_python: str = None) -> list:
    if not isinstance(uid, int) or isinstance(uid, bool) or not UID_BASE <= uid < UID_BASE + SLOTS:
        raise ValueError("uid out of the sandbox range")
    return [root_python or ROOT_PYTHON, "-I", "-S", "-c", SWEEP, str(uid)]


def sweep_uid(uid: int) -> None:
    """Kill anything still running as the slot's uid before the slot is used
    again: a child that got past its own death, or anything it started."""
    try:
        subprocess.run(sweep_command(uid), env={}, cwd="/", timeout=10,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as e:
        log(f"sweep of uid {uid} failed ({type(e).__name__})")


def exit_status(rc):
    """NS_INIT reports a child killed by signal N as exit 128 + N; give it
    back as -N, the way subprocess reports a signal."""
    if isinstance(rc, int) and 128 < rc < 128 + 65:
        return -(rc - 128)
    return rc


def child_env() -> dict:
    """Built from nothing. This process holds every fly secret, and the
    first steps run as root, so no loader or interpreter variable either."""
    return {"PATH": "/usr/bin:/bin", "PYTHONIOENCODING": "utf-8", "LANG": "C.UTF-8"}


def validate_request(req) -> tuple:
    """(spec string, wall seconds, code dict) or ValueError."""
    if not isinstance(req, dict) or req.get("op") != "run":
        raise ValueError("unknown op")
    spec = req.get("spec")
    if not isinstance(spec, str) or len(spec.encode()) > MAX_SPEC_BYTES:
        raise ValueError("bad spec")
    parsed = json.loads(spec)
    if not isinstance(parsed, dict):
        raise ValueError("bad spec")
    try:
        wall = float(parsed.get("wall_seconds") or MAX_WALL_SECONDS)
    except (TypeError, ValueError):
        raise ValueError("bad spec")
    wall = max(1.0, min(wall + WALL_MARGIN_SECONDS, MAX_WALL_SECONDS))
    code = req.get("code")
    if not isinstance(code, dict) or set(code) != CODE_FILES:
        raise ValueError("code must be exactly the sandbox's files")
    if any(not isinstance(v, str) for v in code.values()):
        raise ValueError("code must be text")
    if sum(len(v.encode()) for v in code.values()) > MAX_CODE_BYTES:
        raise ValueError("code too large")
    return spec, wall, code


def check_pipe_fds(fds) -> None:
    """stdin, stdout, stderr: each must be a pipe."""
    if len(fds) != 3:
        raise ValueError("expected three descriptors")
    for fd in fds:
        if not stat.S_ISFIFO(os.fstat(fd).st_mode):
            raise ValueError("descriptors must be pipes")


def stage_code(code: dict) -> Path:
    """A root-owned, read-only copy of the child's code for one run."""
    STAGE_ROOT.mkdir(mode=0o711, parents=True, exist_ok=True)
    os.chmod(STAGE_ROOT, 0o711)
    stage = Path(tempfile.mkdtemp(dir=STAGE_ROOT))
    os.chmod(stage, 0o755)
    for rel, text in code.items():
        path = stage / rel
        for parent in reversed(path.relative_to(stage).parents):
            d = stage / parent
            if not d.exists():
                d.mkdir(mode=0o755)
                os.chmod(d, 0o755)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.chmod(path, 0o644)
    return stage


def take_slot():
    with _slots_lock:
        return _free_slots.pop(0) if _free_slots else None


def give_slot(slot: int) -> None:
    with _slots_lock:
        _free_slots.append(slot)


def recv_request(conn: socket.socket, deadline: float = None) -> tuple:
    """The three descriptors, then one JSON line, all by `deadline`."""
    if deadline is None:
        deadline = time.monotonic() + RECV_TIMEOUT_S
    conn.settimeout(max(0.001, deadline - time.monotonic()))
    msg, fds, _, _ = socket.recv_fds(conn, 1, 3)
    try:
        if msg != b"F":
            raise ValueError("expected descriptors first")
        return fds, json.loads(recv_line(conn, MAX_REQUEST_BYTES, deadline))
    except BaseException:
        for fd in fds:
            os.close(fd)
        raise


def supervise(proc, conn: socket.socket, wall: float) -> None:
    """Wait for the child. Kill it if the caller goes away or it overruns."""
    deadline = time.monotonic() + wall
    while proc.poll() is None:
        left = deadline - time.monotonic()
        if left <= 0:
            proc.kill()
            break
        readable, _, _ = select.select([conn], [], [], min(0.2, left))
        if readable:
            # Anything, or EOF: the caller is done with this child.
            try:
                conn.recv(1)
            except OSError:
                pass
            proc.kill()
            break
    proc.wait()


def handle(conn: socket.socket) -> None:
    def reply(obj: dict) -> None:
        try:
            conn.sendall((json.dumps(obj) + "\n").encode())
        except OSError:
            pass

    try:
        fds, req = recv_request(conn, time.monotonic() + RECV_TIMEOUT_S)
    except Exception as e:
        reply({"ok": False, "error": "bad_request", "detail": str(e)[:200]})
        return
    # Replies are a line each into an idle socket; the deadline was the
    # request's, not theirs.
    conn.settimeout(RECV_TIMEOUT_S)
    slot = stage = None
    final = None
    try:
        try:
            check_pipe_fds(fds)
            spec, wall, code = validate_request(req)
        except Exception as e:
            reply({"ok": False, "error": "bad_request", "detail": str(e)[:200]})
            return
        slot = take_slot()
        if slot is None:
            reply({"ok": False, "error": "busy"})
            return
        stage = stage_code(code)
        cmd = build_command(uid_for_slot(slot), str(stage / CHILD_SCRIPT), spec)
        started = time.monotonic()
        try:
            proc = subprocess.Popen(cmd, stdin=fds[0], stdout=fds[1], stderr=fds[2],
                                    env=child_env(), cwd="/", close_fds=True)
        except OSError as e:
            log(f"spawn failed ({type(e).__name__})")
            reply({"ok": False, "error": "spawn_failed"})
            return
        # The child holds its ends now; the caller's EOF depends on ours closing.
        for fd in fds:
            os.close(fd)
        fds = []
        reply({"ok": True})
        supervise(proc, conn, wall)
        rc = exit_status(proc.returncode)
        # Outcome and timing only, as in pdf_sandbox._log.
        log(f"slot {slot}: exit {rc} ({time.monotonic() - started:.1f}s)")
        final = {"ok": True, "exit": rc}
    finally:
        for fd in fds:
            try:
                os.close(fd)
            except OSError:
                pass
        if stage is not None:
            shutil.rmtree(stage, ignore_errors=True)
        if slot is not None:
            sweep_uid(uid_for_slot(slot))
            give_slot(slot)
    # Only once the slot and the staged code are back, so a caller that
    # starts the next call at once finds both.
    if final is not None:
        reply(final)


class Handler(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        try:
            handle(self.request)
        except Exception as e:  # one bad request never takes the broker down
            log(f"request failed ({type(e).__name__})")


class Server(GuardedServer):
    max_connections = MAX_CONNECTIONS


def main() -> None:
    if os.geteuid() != 0:
        sys.exit("pdf-sandbox-broker must run as root (it switches uid and namespaces)")
    import pwd
    owner = pwd.getpwnam(SOCKET_OWNER)
    log_to_file("pdf-sandbox-broker.log", owner.pw_gid)
    problems = startup_problems(extra=(ROOT_PYTHON, SETPRIV, PRLIMIT))
    if not os.access(CHILD_PYTHON, os.X_OK):
        problems.append(f"{CHILD_PYTHON} is missing")
    if problems:
        for p in problems:
            log(f"refusing to start: {p}")
        sys.exit(1)
    prepare_socket_dir(SOCKET_PATH)
    # Leftovers from a run the broker didn't outlive: staged code, processes.
    shutil.rmtree(STAGE_ROOT, ignore_errors=True)
    STAGE_ROOT.mkdir(mode=0o711, parents=True, exist_ok=True)
    os.chown(STAGE_ROOT, 0, 0)
    os.chmod(STAGE_ROOT, 0o711)
    for slot in range(SLOTS):
        sweep_uid(uid_for_slot(slot))
    server = bind_server(Server, SOCKET_PATH, Handler, owner.pw_uid, owner.pw_gid)
    log(f"listening on {SOCKET_PATH} for uid {owner.pw_uid}; children run as uid "
        f"{UID_BASE}-{UID_BASE + SLOTS - 1}")
    server.serve_forever()


if __name__ == "__main__":
    main()
