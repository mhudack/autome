"""Read an untrusted PDF in a child process that can be starved and killed.

HUD-28 phase 2. The blood-test upload used to parse (pdfplumber/pdfminer) and
render (pypdfium2) the PDF inside the web process, on the event loop. One
uvicorn process serves the whole site, so a hostile PDF stalled everyone, and
measured locally:

  * a 400 KB compressed-stream bomb took 875 MB of memory, growing with size
  * one 14400 pt page rendered at scale 2 asked for a multi-GB bitmap
  * a 5.6 MB PDF of 20,000 pages held the event loop for 42 s
  * one 32 KB text line spent 11 s in the parser's regexes

So both now run here, in a fresh interpreter per call (not a thread: pdfium
is not thread-safe and a thread cannot be killed), with:

  * an address-space ceiling (RLIMIT_AS) plus a peak-RSS watchdog
  * a CPU-seconds ceiling (RLIMIT_CPU) plus a wall-clock timeout, after which
    the parent kills it
  * no core dumps (a core of this process is a copy of someone's lab report)
  * no environment: the child does not inherit DATABASE_URL or any API key
  * the PDF in over stdin and the result out as JSON on stdout; nothing is
    written to disk

Platform behavior. Production is Linux (Fly), development is macOS:

  * Linux: RLIMIT_AS is enforced by the kernel, so an allocation past the
    ceiling fails inside the child (MemoryError, or pdfium aborting). The
    watchdog is a second line.
  * macOS: the kernel does not enforce RLIMIT_AS (setrlimit either refuses it
    or accepts it and ignores it), so memory is bounded only by the watchdog,
    which samples peak RSS every 20 ms and kills the child once it is over.
    That is best-effort: a single allocation can overshoot between samples.
  * RLIMIT_CPU and the wall-clock kill behave the same on both.

The page count is read first, by pdfium, inside the child, and a PDF over the
page limit is refused before any text is parsed or page rendered.

Whose child (HUD-75). Run as uvicorn's own uid, a pdfium exploit could read
/proc/<parent>/environ, the Claude credentials and the git config, and reach
Postgres. So in production the child is started by a small root broker
(scripts/pdf-sandbox-broker.py, over a unix socket only daniel can open) as a
uid of its own, in empty network, IPC, mount and PID namespaces with a
/proc of its own (hidepid=invisible), with no_new_privs, no capabilities, no
supplementary groups, RLIMIT_FSIZE 0, a small RLIMIT_NOFILE and the broker's
own RLIMIT_AS and RLIMIT_CPU ceilings; the child drops RLIMIT_NPROC to 0
itself once its watchdog thread is up. The parent hands the broker the three pipe ends (SCM_RIGHTS),
so the JSON protocol, the caps and the error mapping are the same either way.

Without the broker (macOS, CI, tests) the child is started here, as this
process's own uid, and a warning says so at startup. On Fly (FLY_APP_NAME
set) there is no fallback: no broker means PdfSandboxError.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import signal
import socket
import sys
import time
from dataclasses import asdict, dataclass
from typing import Optional

logger = logging.getLogger(__name__)

# A PDF starts with "%PDF-". The spec lets readers accept junk before it, and
# real readers look within the first 1 KB, so that much leading whitespace is
# allowed and nothing else.
_MAGIC = b"%PDF-"
_MAGIC_WINDOW = 1024

TOO_COMPLEX = "This PDF is too large or complex to read."

# The child exits with this when the watchdog trips, so the parent can tell a
# memory overrun from a crash.
_EXIT_MEMORY = 86


@dataclass(frozen=True)
class Limits:
    memory_bytes: int = 1536 * 1024 * 1024
    cpu_seconds: int = 40
    wall_seconds: float = 45.0
    max_pages: int = 30
    # Neither side of a rendered page exceeds this; the vision read does not
    # need more, and it bounds a bitmap at ~25 MB however big the page claims
    # to be.
    max_render_px: int = 2500
    max_render_scale: float = 2.0
    # The child's whole reply. Ten 2500 px PNGs in base64 fit easily.
    max_output_bytes: int = 64 * 1024 * 1024


DEFAULT_LIMITS = Limits()

# Each child may use up to memory_bytes; two at once keeps the worst case
# well inside the machine.
_MAX_CONCURRENT = 2
_semaphores: dict = {}
# How long a call waits for a free slot before giving up (PdfSandboxBusy).
# Unbounded, one slow upload queued every other one behind it.
SLOT_WAIT_SECONDS = 30.0

# The root broker that starts the child as its own uid with no network
# (scripts/pdf-sandbox-broker.py, started by scripts/start.sh).
BROKER_SOCKET = os.getenv("PDF_SANDBOX_SOCKET", "/run/pdf-sandbox/broker.sock")

# The files the child needs, sent to the broker on each call so the child
# runs the code this process runs (the volume checkout under --reload), from
# a root-owned copy the child's uid can read. The broker accepts these paths
# and no others; test_pdf_sandbox_broker.py checks the two lists agree.
CHILD_CODE_FILES = (
    "backend/services/pdf_sandbox.py",
    "pipeline/__init__.py",
    "pipeline/blood_test_parser.py",
    "pipeline/imaging_report_parser.py",
)
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# The child's own limits beside the ones above. A PDF reader needs no files
# beyond its imports, no processes and no file writes.
CHILD_MAX_OPEN_FILES = 64


class PdfRefused(Exception):
    """The PDF is refused. str(e) is safe to show the person, and `code` is
    the stable error code the upload returns with it: 'too_complex' for too
    many pages or an overrun, 'nothing_found' for a file that can't be read."""

    def __init__(self, message: str, code: str = "too_complex", kind: Optional[str] = None,
                 pages: Optional[int] = None):
        super().__init__(message)
        self.code = code
        # The sandbox's reason ('too_many_pages', 'too_many_pages_to_read')
        # and the page count, where there is one.
        self.kind = kind
        self.pages = pages


class PdfTooComplex(PdfRefused):
    """The child ran out of memory, CPU or time, or died reading the file."""

    def __init__(self, reason: str):
        super().__init__(TOO_COMPLEX)
        self.reason = reason


class PdfSandboxBusy(Exception):
    """Both sandbox slots stayed taken for SLOT_WAIT_SECONDS. Nothing is
    wrong with the file or the sandbox; try again shortly."""


class PdfParseFailed(Exception):
    """The text parser raised. The caller may still try the AI read."""


class PdfSandboxError(RuntimeError):
    """The sandbox itself is broken (a missing library, a bad interpreter).
    This is our fault, not the file's."""


def looks_like_pdf(data: bytes) -> bool:
    """True if the bytes start with %PDF- after at most 1 KB of whitespace."""
    head = data[:_MAGIC_WINDOW + len(_MAGIC)]
    stripped = head.lstrip(b" \t\r\n\f\x00")
    return (stripped.startswith(_MAGIC)
            and len(head) - len(stripped) <= _MAGIC_WINDOW)


async def parse(data: bytes, limits: Limits = DEFAULT_LIMITS) -> dict:
    """parse_blood_test_pdf() on the bytes, in the sandbox.

    Raises PdfRefused (too many pages, unreadable), PdfTooComplex (overrun),
    PdfParseFailed (the parser raised) or PdfSandboxError."""
    out = await _run("parse", data, limits)
    return out["result"]


async def parse_imaging(data: bytes, limits: Limits = DEFAULT_LIMITS) -> dict:
    """parse_imaging_report_pdf() on the bytes, in the sandbox. Raises the
    same exceptions as parse()."""
    out = await _run("imaging", data, limits)
    return out["result"]


async def render(data: bytes, max_pages: int, limits: Limits = DEFAULT_LIMITS,
                 all_pages: bool = False) -> list:
    """PNG bytes for up to max_pages pages, each side at most max_render_px.

    all_pages: a PDF of more than max_pages pages is refused (PdfRefused,
    too_complex) instead of having its first max_pages rendered, for a
    caller that must see the whole document or none of it."""
    out = await _run("render", data, limits, max_pages=max_pages, all_pages=all_pages)
    return [base64.b64decode(p) for p in out["pages"]]


# ---------------------------------------------------------------------------
# Parent side
# ---------------------------------------------------------------------------

def _semaphore() -> asyncio.Semaphore:
    # One per event loop: an asyncio primitive cannot be shared across loops.
    loop = asyncio.get_running_loop()
    sem = _semaphores.get(loop)
    if sem is None:
        _semaphores.clear()
        sem = _semaphores[loop] = asyncio.Semaphore(_MAX_CONCURRENT)
    return sem


def sandbox_mode() -> str:
    """'broker' or 'local'. Always the broker on Fly, where a missing broker
    is an error rather than a reason to read PDFs as uvicorn's uid, and no
    setting changes that. Elsewhere PDF_SANDBOX_MODE forces one, and
    otherwise the broker whenever its socket exists."""
    if os.getenv("FLY_APP_NAME"):
        return "broker"
    forced = (os.getenv("PDF_SANDBOX_MODE") or "").strip().lower()
    if forced in ("broker", "local"):
        return forced
    return "broker" if os.path.exists(BROKER_SOCKET) else "local"


def log_mode() -> None:
    """One line at startup saying whose uid reads uploaded PDFs."""
    if sandbox_mode() == "broker":
        logger.info("pdf sandbox: PDFs are read by the root broker at %s, as a uid of their "
                    "own with no network", BROKER_SOCKET)
    else:
        logger.warning("pdf sandbox: no broker at %s; PDFs are read by a child running as "
                       "this process's own uid, with its network. Development only.",
                       BROKER_SOCKET)


def _child_code() -> dict:
    code = {}
    for rel in CHILD_CODE_FILES:
        with open(os.path.join(_REPO_ROOT, rel), encoding="utf-8") as f:
            code[rel] = f.read()
    return code


class _BrokerProc:
    """The child as the broker runs it, behind the interface _run uses from
    an asyncio subprocess: stdin, stdout, stderr, wait(), kill(), returncode.

    The broker holds the child; this end holds the control connection. Its
    first reply says the child started, its second gives the exit status
    (negative for a signal, as from subprocess). kill() half-closes the
    connection, and the broker kills the child when it sees that."""

    def __init__(self):
        self.returncode = None
        self.stdin = self.stdout = self.stderr = None
        self._ctl_reader = self._ctl_writer = None
        self._transports = []

    @classmethod
    async def start(cls, spec: str) -> "_BrokerProc":
        self = cls()
        loop = asyncio.get_running_loop()
        in_r, in_w = os.pipe()
        out_r, out_w = os.pipe()
        err_r, err_w = os.pipe()
        request = (json.dumps({"op": "run", "spec": spec, "code": _child_code()}) + "\n").encode()
        try:
            sock = await asyncio.to_thread(_broker_send, request, [in_r, out_w, err_w])
        except BaseException:
            for fd in (in_w, out_r, err_r):
                _close_fd(fd)
            raise
        finally:
            # The child's ends now belong to the broker (or to nobody).
            for fd in (in_r, out_w, err_w):
                _close_fd(fd)
        try:
            self._ctl_reader, self._ctl_writer = await asyncio.open_unix_connection(sock=sock)
            started = await _read_reply(self._ctl_reader, 10.0)
            if not started.get("ok"):
                if started.get("error") == "busy":
                    raise PdfSandboxBusy()
                raise PdfSandboxError(f"PDF broker refused: {started.get('error')}")

            self.stdout = asyncio.StreamReader(limit=1 << 16)
            t, _ = await loop.connect_read_pipe(
                lambda: asyncio.StreamReaderProtocol(self.stdout), os.fdopen(out_r, "rb", 0))
            out_r = None
            self._transports.append(t)
            self.stderr = asyncio.StreamReader(limit=1 << 16)
            t, _ = await loop.connect_read_pipe(
                lambda: asyncio.StreamReaderProtocol(self.stderr), os.fdopen(err_r, "rb", 0))
            err_r = None
            self._transports.append(t)
            t, proto = await loop.connect_write_pipe(
                asyncio.streams.FlowControlMixin, os.fdopen(in_w, "wb", 0))
            in_w = None
            self._transports.append(t)
            self.stdin = asyncio.StreamWriter(t, proto, None, loop)
        except BaseException:
            for fd in (in_w, out_r, err_r):
                if fd is not None:
                    _close_fd(fd)
            self._close()
            raise
        return self

    async def wait(self) -> int:
        if self.returncode is None:
            try:
                reply = await _read_reply(self._ctl_reader, None)
                rc = reply.get("exit")
                self.returncode = rc if isinstance(rc, int) else None
            finally:
                self._close()
        return self.returncode

    def kill(self) -> None:
        if self._ctl_writer is not None and not self._ctl_writer.is_closing():
            try:
                self._ctl_writer.write_eof()
            except (OSError, RuntimeError):
                pass

    def _close(self) -> None:
        for t in self._transports:
            t.close()
        self._transports = []
        if self._ctl_writer is not None:
            self._ctl_writer.close()


def _close_fd(fd: int) -> None:
    try:
        os.close(fd)
    except OSError:
        pass


def _broker_send(request: bytes, fds: list) -> socket.socket:
    """Connect to the broker and hand it the child's three pipe ends, then
    the request. Blocking; run in a thread."""
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.settimeout(5.0)
        sock.connect(BROKER_SOCKET)
        socket.send_fds(sock, [b"F"], fds)
        sock.sendall(request)
        sock.setblocking(False)
        return sock
    except BaseException:
        sock.close()
        raise


async def _read_reply(reader, timeout) -> dict:
    line = await asyncio.wait_for(reader.readline(), timeout)
    try:
        reply = json.loads(line)
    except ValueError:
        reply = None
    if not isinstance(reply, dict):
        # The broker went away mid-call.
        raise PdfSandboxError("PDF broker gave no reply")
    return reply


async def _spawn(spec: str):
    if sandbox_mode() == "broker":
        try:
            return await _BrokerProc.start(spec)
        except (PdfSandboxBusy, PdfSandboxError):
            raise
        except (OSError, asyncio.TimeoutError) as e:
            raise PdfSandboxError(f"PDF broker unavailable ({type(e).__name__})")
    return await asyncio.create_subprocess_exec(
        # -I: ignore PYTHON* env vars and the user site; -B: write no .pyc.
        sys.executable, "-I", "-B", os.path.abspath(__file__), spec,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=_child_env(),
        cwd="/",
    )


def _child_env() -> dict:
    # Nothing from the server's environment: no database URL, no API keys.
    env = {"PATH": os.defpath, "PYTHONIOENCODING": "utf-8", "LANG": "C.UTF-8"}
    # pypdfium2 finds its bundled library itself; keep the loader path in case
    # the image relies on it.
    if os.environ.get("LD_LIBRARY_PATH"):
        env["LD_LIBRARY_PATH"] = os.environ["LD_LIBRARY_PATH"]
    return env


async def _run(mode: str, data: bytes, limits: Limits, max_pages: int = 0,
               all_pages: bool = False) -> dict:
    spec = json.dumps({**asdict(limits), "mode": mode, "render_pages": max_pages,
                       "all_pages": bool(all_pages)})
    started = time.monotonic()
    sem = _semaphore()
    try:
        await asyncio.wait_for(sem.acquire(), SLOT_WAIT_SECONDS)
    except asyncio.TimeoutError:
        logger.info("pdf sandbox: %s -> busy (no slot in %.0fs)", mode, SLOT_WAIT_SECONDS)
        raise PdfSandboxBusy()
    try:
        proc = await _spawn(spec)
        try:
            out = await asyncio.wait_for(_exchange(proc, data, limits), limits.wall_seconds)
        except asyncio.TimeoutError:
            _log(mode, "timeout", proc, started)
            raise PdfTooComplex("timeout")
        finally:
            # Covers the timeout, an oversized reply and a cancelled request
            # (the client went away): the child never outlives the call.
            if proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                try:
                    await proc.wait()
                except BaseException:
                    pass
    finally:
        sem.release()

    rc = proc.returncode
    if rc == _EXIT_MEMORY:
        _log(mode, "memory", proc, started)
        raise PdfTooComplex("memory")
    if rc is not None and rc < 0:
        # SIGXCPU (CPU limit), SIGKILL, or pdfium aborting/segfaulting on the
        # file. All of them mean this file cannot be read here.
        reason = "cpu" if rc == -getattr(signal, "SIGXCPU", 24) else f"signal {-rc}"
        _log(mode, reason, proc, started)
        raise PdfTooComplex(reason)
    try:
        reply = json.loads(out)
    except ValueError:
        reply = None
    if rc != 0 or not isinstance(reply, dict):
        _log(mode, f"exit {rc}", proc, started)
        raise PdfSandboxError(f"PDF worker exited {rc}")

    kind = reply.get("kind")
    _log(mode, kind, proc, started)
    if kind == "ok":
        return reply
    if kind == "memory":
        raise PdfTooComplex("memory")
    if kind == "too_many_pages":
        raise PdfRefused(f"This PDF has {reply.get('pages')} pages. One upload can take up to "
                         f"{limits.max_pages}. Upload the lab report on its own.",
                         kind=kind, pages=reply.get("pages"))
    if kind == "too_many_pages_to_read":
        raise PdfRefused(f"This PDF has {reply.get('pages')} pages. Claude can read up to "
                         f"{max_pages}. Upload only the pages with your results.",
                         kind=kind, pages=reply.get("pages"))
    if kind == "unreadable":
        if mode in _PARSERS:
            raise PdfParseFailed("unreadable")
        raise PdfRefused("Could not read this PDF.", code="nothing_found")
    if kind == "parse_error":
        raise PdfParseFailed(reply.get("error") or "parse error")
    if kind == "import_error":
        raise PdfSandboxError("PDF library not available")
    raise PdfSandboxError(f"PDF worker replied {kind!r}")


async def _exchange(proc, data: bytes, limits: Limits) -> bytes:
    async def feed():
        try:
            proc.stdin.write(data)
            await proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass  # the child died early; its exit status says why
        finally:
            try:
                proc.stdin.close()
            except Exception:
                pass

    async def read_capped(stream, cap, keep_tail=False):
        buf = bytearray()
        while True:
            chunk = await stream.read(1 << 16)
            if not chunk:
                return bytes(buf)
            buf += chunk
            if len(buf) > cap:
                if not keep_tail:
                    raise PdfTooComplex("output")
                # stderr: pdfminer can warn 20,000 times. Keep the tail only.
                del buf[:-cap]

    _, out, _ = await asyncio.gather(
        feed(),
        read_capped(proc.stdout, limits.max_output_bytes),
        read_capped(proc.stderr, 8192, keep_tail=True),
    )
    await proc.wait()
    return out


def _log(mode, outcome, proc, started):
    # Outcome and timing only. Never the child's stderr: a parser exception
    # can quote text from the report.
    logger.info("pdf sandbox: %s -> %s (exit %s, %.1fs)", mode, outcome,
                proc.returncode, time.monotonic() - started)


# ---------------------------------------------------------------------------
# Child side. Runs as `python -I -B pdf_sandbox.py '<spec json>'`, PDF on stdin.
# Only the standard library is imported before the limits are in place.
# ---------------------------------------------------------------------------

# The text parsers the child can run, by mode: (module, function). Each takes
# a file-like object.
_PARSERS = {
    "parse": ("pipeline.blood_test_parser", "parse_blood_test_pdf"),
    "imaging": ("pipeline.imaging_report_parser", "parse_imaging_report_pdf"),
}

_PR_SET_DUMPABLE = 4
_PR_SET_NO_NEW_PRIVS = 38


def _prctl(option: int, arg: int) -> None:
    """Linux only; a no-op elsewhere. Under the broker no_new_privs is
    already set; the same-uid fallback gets it here."""
    if not sys.platform.startswith("linux"):
        return
    try:
        import ctypes
        ctypes.CDLL(None, use_errno=True).prctl(option, arg, 0, 0, 0)
    except Exception:
        pass


def _apply_limits(spec: dict) -> None:
    import resource

    # Not ptrace-able or core-dumpable by another process of the same uid,
    # and nothing it execs can gain privileges.
    _prctl(_PR_SET_DUMPABLE, 0)
    _prctl(_PR_SET_NO_NEW_PRIVS, 1)
    # No file writes (pipes are not files), a handful of descriptors. The
    # broker sets both before exec; the fallback child gets them here.
    for res, value in ((resource.RLIMIT_FSIZE, 0),
                       (resource.RLIMIT_NOFILE, CHILD_MAX_OPEN_FILES)):
        try:
            soft, hard = resource.getrlimit(res)
            if hard != resource.RLIM_INFINITY:
                value = min(value, hard)
            resource.setrlimit(res, (value, value))
        except (ValueError, OSError):
            pass

    # Best-effort on macOS (not enforced there); enforced on Linux.
    try:
        resource.setrlimit(resource.RLIMIT_AS, (spec["memory_bytes"], spec["memory_bytes"]))
    except (ValueError, OSError, AttributeError):
        pass
    cpu = int(spec["cpu_seconds"])
    try:
        resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu + 5))
    except (ValueError, OSError):
        pass
    try:
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    except (ValueError, OSError):
        pass


def _forbid_processes() -> None:
    """RLIMIT_NPROC 0: no fork, no exec'd helper, no new thread. Set after the
    watchdog thread starts, since a thread counts as a process here."""
    import resource
    try:
        resource.setrlimit(resource.RLIMIT_NPROC, (0, 0))
    except (ValueError, OSError, AttributeError):
        pass


def _start_watchdog(limit_bytes: int) -> None:
    """Kill this process once its peak RSS passes the limit. The only memory
    bound on macOS; a second one on Linux. pdfium and zlib release the GIL
    while they work, so this thread keeps running while they allocate."""
    import resource
    import threading

    # ru_maxrss is bytes on macOS and kilobytes on Linux.
    scale = 1 if sys.platform == "darwin" else 1024

    def watch():
        while True:
            if resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * scale > limit_bytes:
                os._exit(_EXIT_MEMORY)
            time.sleep(0.02)

    threading.Thread(target=watch, daemon=True).start()


def _page_count(pdfium, data: bytes):
    """The page count, or None if pdfium cannot open the file."""
    try:
        doc = pdfium.PdfDocument(data)
    except Exception:
        return None, None
    return doc, len(doc)


def _caused_by_memory(e: BaseException) -> bool:
    seen = set()
    while e is not None and id(e) not in seen:
        if isinstance(e, MemoryError):
            return True
        seen.add(id(e))
        e = e.__cause__ or e.__context__
    return False


def _json_default(o):
    if hasattr(o, "isoformat"):
        return o.isoformat()
    return str(o)


def _child_main(spec: dict) -> dict:
    _apply_limits(spec)
    _start_watchdog(int(spec["memory_bytes"]))
    _forbid_processes()
    # pdfminer logs a warning per malformed object, 20,000 of them for one
    # file seen; it only costs time here.
    logging.disable(logging.CRITICAL)

    data = sys.stdin.buffer.read()

    try:
        import pypdfium2 as pdfium
    except ImportError:
        return {"kind": "import_error"}

    doc, pages = _page_count(pdfium, data)
    if doc is None:
        return {"kind": "unreadable"}
    try:
        if pages > int(spec["max_pages"]):
            return {"kind": "too_many_pages", "pages": pages}

        if spec["mode"] == "render":
            if spec.get("all_pages") and pages > max(1, int(spec["render_pages"])):
                return {"kind": "too_many_pages_to_read", "pages": pages}
            try:
                return {"kind": "ok", "pages": _render(doc, spec)}
            except MemoryError:
                raise
            except Exception as e:
                # A page pdfium can't load or render (a /Count that lies, a
                # broken page tree) is the file's fault: unreadable, not a
                # crash the upload would report as an outage.
                if _caused_by_memory(e):
                    return {"kind": "memory"}
                return {"kind": "unreadable"}
    finally:
        try:
            doc.close()
        except Exception:
            pass

    # A text parse: "parse" (blood test) or "imaging" (radiology report).
    if spec["mode"] not in _PARSERS:
        return {"kind": "bad_mode"}
    module_name, func_name = _PARSERS[spec["mode"]]
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    sys.path.insert(0, root)
    try:
        import importlib
        parser = getattr(importlib.import_module(module_name), func_name)
    except (ImportError, AttributeError):
        return {"kind": "import_error"}
    import io
    try:
        result = parser(io.BytesIO(data))
    except MemoryError:
        raise
    except Exception as e:
        # Under RLIMIT_AS a failed allocation surfaces as a MemoryError that
        # pdfplumber re-raises wrapped (PdfminerException), so look down the
        # chain: an overrun is refused, not handed on to the AI read.
        if _caused_by_memory(e):
            return {"kind": "memory"}
        # The type only: the message can quote the report.
        return {"kind": "parse_error", "error": type(e).__name__}
    # Round-trip so anything odd in the result (datetimes) is plain JSON.
    return {"kind": "ok", "result": json.loads(json.dumps(result, default=_json_default))}


def _render(doc, spec: dict) -> list:
    import io

    max_px = float(spec["max_render_px"])
    max_scale = float(spec["max_render_scale"])
    count = min(len(doc), max(1, int(spec["render_pages"])))
    out = []
    for i in range(count):
        page = doc[i]
        try:
            w, h = page.get_size()
            longest = max(w, h, 1.0)
            # At scale 1 a point is a pixel, so this caps the longest side.
            scale = min(max_scale, max_px / longest)
            pil = page.render(scale=scale).to_pil().convert("RGB")
            buf = io.BytesIO()
            pil.save(buf, format="PNG")
            out.append(base64.b64encode(buf.getvalue()).decode("ascii"))
        finally:
            page.close()
    return out


if __name__ == "__main__":
    try:
        _spec = json.loads(sys.argv[1])
        _reply = _child_main(_spec)
    except MemoryError:
        _reply = {"kind": "memory"}
    sys.stdout.write(json.dumps(_reply))
    sys.stdout.flush()
    sys.exit(0)
