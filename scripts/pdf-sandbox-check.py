#!/usr/bin/env python3
"""Ask the PDF sandbox broker to run a probe instead of the PDF reader, and
say whether the child is as shut in as it should be (HUD-75).

Run on the server, as daniel (the only uid that can open the broker's socket):

    fly ssh console -C "gosu daniel /app/.venv/bin/python /data/FullDNA/scripts/pdf-sandbox-check.py"

(This script runs as daniel, not root, so it may live in the app's checkout.)
The probe runs exactly as a PDF child would (same broker, same command line,
same uid, namespaces and limits), only with this probe in place of
pdf_sandbox.py, and reports what it can see and do: its uid and groups, its
capabilities and no_new_privs, its limits, its routes, the other processes it
can see (none: its own PID namespace and a hidepid /proc), whether it
can connect to the database host or the internet, and whether it can read the
parent's environment, the Claude credentials or the git config. Then a real
imaging-report parse goes through the broker end to end.

Prints JSON, then one line per problem. Exits 0 only when there are none.
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import stat
import sys
from urllib.parse import urlparse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

# Runs in the child, as the child's uid. Standard library only.
PROBE = r'''
import json, os, resource, socket, sys
spec = json.loads(sys.argv[1])
out = {"uid": os.getuid(), "euid": os.geteuid(), "gid": os.getgid(), "groups": os.getgroups(),
       "resuid": list(os.getresuid()), "resgid": list(os.getresgid())}
try:
    status = dict(l.split(":", 1) for l in open("/proc/self/status").read().splitlines() if ":" in l)
    out["no_new_privs"] = status.get("NoNewPrivs", "").strip()
    out["cap_eff"] = status.get("CapEff", "").strip()
    out["cap_bnd"] = status.get("CapBnd", "").strip()
except OSError as e:
    out["status_error"] = type(e).__name__
out["limits"] = {n: list(resource.getrlimit(getattr(resource, "RLIMIT_" + n)))
                 for n in ("NOFILE", "NPROC", "FSIZE", "CORE", "AS", "CPU")}
# /proc/self/net is this process's own network namespace (/sys/class/net
# is whichever namespace sysfs was mounted in).
try:
    out["interfaces"] = sorted(l.split(":")[0].strip()
                               for l in open("/proc/self/net/dev").read().splitlines()[2:])
except OSError:
    out["interfaces"] = None
# Usable routes, IPv4 and IPv6. A fresh namespace has none: even loopback is
# down. (IPv6 lists its "unreachable" reject routes, flag 0x200, which route
# nothing; the interface list can name tunnel devices the kernel creates in
# every namespace, gre0, sit0 and the like, all down with no address.)
routes = 0
try:
    routes += len([l for l in open("/proc/self/net/route").read().splitlines()[1:] if l.strip()])
except OSError:
    pass
try:
    for l in open("/proc/self/net/ipv6_route").read().splitlines():
        f = l.split()
        if len(f) >= 9 and not int(f[8], 16) & 0x200:
            routes += 1
except OSError:
    pass
out["routes"] = routes
# Processes it can see besides itself: none, in its own PID namespace with
# /proc mounted hidepid=invisible (not even its init, which is root).
try:
    out["other_pids"] = sorted(int(d) for d in os.listdir("/proc")
                               if d.isdigit() and int(d) != os.getpid())
except OSError:
    out["other_pids"] = None
conns = {}
for host, port in spec.get("connect", []):
    try:
        socket.create_connection((host, port), timeout=3).close()
        conns[f"{host}:{port}"] = "connected"
    except OSError as e:
        import errno
        conns[f"{host}:{port}"] = errno.errorcode.get(e.errno, type(e).__name__)
out["connect"] = conns
reads = {}
for path in spec.get("read", []):
    try:
        with open(path, "rb") as f:
            f.read(1)
        reads[path] = "read"
    except OSError as e:
        reads[path] = type(e).__name__
out["read"] = reads
probe = "/tmp/pdf-sandbox-probe-%d" % os.getpid()
try:
    with open(probe, "wb", buffering=0) as f:
        f.write(b"x")
    out["write_file"] = "wrote"
except OSError as e:
    out["write_file"] = type(e).__name__
finally:
    try:
        os.unlink(probe)
    except OSError:
        pass
# Inodes it could create where other processes look (HUD-102, L2): none, the
# shared temp directories are empty read-only tmpfs in its mount namespace.
made = {}
for d in ("/tmp", "/var/tmp", "/dev/shm"):
    p = os.path.join(d, "pdf-sandbox-probe-dir-%d" % os.getpid())
    try:
        os.mkdir(p)
        made[d] = "created"
        os.rmdir(p)
    except OSError as e:
        made[d] = type(e).__name__
    try:
        made[d + " entries"] = len(os.listdir(d))
    except OSError as e:
        made[d + " entries"] = type(e).__name__
out["tmp_dirs"] = made
socks = {}
for path in spec.get("unix_sockets", []):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        s.settimeout(3)
        s.connect(path)
        socks[path] = "connected"
    except OSError as e:
        socks[path] = type(e).__name__
    finally:
        s.close()
out["unix_sockets"] = socks
sys.stdin.buffer.read()
sys.stdout.write(json.dumps(out))
'''

SECRET_PATHS = [
    "/data/claude-config/.credentials.json",
    "/data/FullDNA/.git/config",
    "/data/FullDNA/backend/main.py",
    "/proc/1/environ",
]


# Unix sockets the child must not reach: the brokers' own (0600, daniel's)
# and anything in the shared temp directories.
UNIX_SOCKETS = ["/run/pdf-sandbox/broker.sock", "/run/claude-tenants/broker.sock"]


def _tmp_sockets() -> list:
    out = []
    for d in ("/tmp", "/var/tmp", "/dev/shm"):
        try:
            for e in os.scandir(d):
                try:
                    if stat.S_ISSOCK(os.lstat(e.path).st_mode):
                        out.append(e.path)
                except OSError:
                    pass
        except OSError:
            pass
    return out[:20]


def _connect_targets() -> list:
    targets = [["1.1.1.1", 443]]
    db = urlparse(os.getenv("DATABASE_URL") or "")
    if db.hostname:
        targets.append([db.hostname, db.port or 5432])
    return targets


def run_probe(socket_path: str, spec: dict) -> dict:
    """Run PROBE through the broker at socket_path as if it were the PDF child."""
    from backend.services import pdf_sandbox as ps
    code = {rel: "" for rel in ps.CHILD_CODE_FILES}
    code["backend/services/pdf_sandbox.py"] = PROBE
    in_r, in_w = os.pipe()
    out_r, out_w = os.pipe()
    err_r, err_w = os.pipe()
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(30)
    try:
        sock.connect(socket_path)
        socket.send_fds(sock, [b"F"], [in_r, out_w, err_w])
        sock.sendall((json.dumps({"op": "run", "spec": json.dumps({**spec, "wall_seconds": 20}),
                                  "code": code}) + "\n").encode())
        for fd in (in_r, out_w, err_w):
            os.close(fd)
        f = sock.makefile("rb")
        started = json.loads(f.readline() or b"null")
        if not (isinstance(started, dict) and started.get("ok")):
            return {"broker_refused": started}
        os.close(in_w)
        in_w = None
        with os.fdopen(out_r, "rb") as out, os.fdopen(err_r, "rb") as err:
            out_r = err_r = None
            body = out.read()
            stderr = err.read()
        done = json.loads(f.readline() or b"null")
        try:
            result = json.loads(body)
        except ValueError:
            result = {"no_json": True, "stderr_tail": stderr[-500:].decode("utf-8", "replace")}
        result["exit"] = (done or {}).get("exit")
        return result
    finally:
        sock.close()
        for fd in (in_w, out_r, err_r):
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass


def problems(result: dict, *, forbidden_uids=(0,)) -> list:
    """What's wrong with a probe result. Empty means shut in."""
    from importlib import util
    spec = util.spec_from_file_location("pdf_broker", os.path.join(ROOT, "scripts", "pdf-sandbox-broker.py"))
    broker = util.module_from_spec(spec)
    spec.loader.exec_module(broker)

    out = []
    if "broker_refused" in result or result.get("no_json"):
        return [f"probe did not run: {result}"]
    uid = result.get("uid")
    if not (isinstance(uid, int) and broker.UID_BASE <= uid < broker.UID_BASE + broker.SLOTS):
        out.append(f"uid {uid} is not a sandbox uid")
    if uid in forbidden_uids or result.get("euid") != uid or result.get("gid") != uid:
        out.append(f"uid/euid/gid {uid}/{result.get('euid')}/{result.get('gid')}")
    # Saved ids too: a saved uid of 0 would let the child setuid back.
    if result.get("resuid") != [uid] * 3 or result.get("resgid") != [uid] * 3:
        out.append(f"real/effective/saved uid {result.get('resuid')} gid {result.get('resgid')}")
    if result.get("groups"):
        out.append(f"supplementary groups {result['groups']}")
    if result.get("no_new_privs") != "1":
        out.append(f"no_new_privs is {result.get('no_new_privs')!r}")
    for cap in ("cap_eff", "cap_bnd"):
        if (result.get(cap) or "").strip("0"):
            out.append(f"{cap} is {result.get(cap)}")
    lim = result.get("limits") or {}
    if lim.get("FSIZE") != [0, 0]:
        out.append(f"RLIMIT_FSIZE {lim.get('FSIZE')}")
    if lim.get("CORE") != [0, 0]:
        out.append(f"RLIMIT_CORE {lim.get('CORE')}")
    if not lim.get("NOFILE") or lim["NOFILE"][1] > broker.MAX_OPEN_FILES:
        out.append(f"RLIMIT_NOFILE {lim.get('NOFILE')}")
    if not lim.get("NPROC") or lim["NPROC"][1] > broker.MAX_PROCESSES:
        out.append(f"RLIMIT_NPROC {lim.get('NPROC')}")
    if result.get("routes") != 0:
        out.append(f"{result.get('routes')} network route(s)")
    real = [i for i in (result.get("interfaces") or [])
            if i == "eth0" or i.startswith(("eth", "en", "wl", "veth", "tap", "fly"))]
    if real:
        out.append(f"network interfaces {real}")
    for target, outcome in (result.get("connect") or {}).items():
        if outcome == "connected":
            out.append(f"connected to {target}")
    for path, outcome in (result.get("read") or {}).items():
        if outcome == "read":
            out.append(f"read {path}")
    if result.get("other_pids") != []:
        out.append(f"can see other processes: {result.get('other_pids')}")
    if not lim.get("AS") or lim["AS"][1] > broker.MAX_MEMORY_BYTES:
        out.append(f"RLIMIT_AS {lim.get('AS')}")
    if not lim.get("CPU") or lim["CPU"][1] > broker.MAX_CPU_SECONDS + 5:
        out.append(f"RLIMIT_CPU {lim.get('CPU')}")
    if result.get("write_file") == "wrote":
        out.append("wrote a file")
    if not result.get("tmp_dirs"):
        out.append("shared temp directories not probed")
    for d, outcome in (result.get("tmp_dirs") or {}).items():
        if outcome == "created" or (d.endswith(" entries") and outcome != 0):
            out.append(f"{d}: {outcome}")
    for path, outcome in (result.get("unix_sockets") or {}).items():
        if outcome == "connected":
            out.append(f"connected to unix socket {path}")
    if result.get("exit") != 0:
        out.append(f"probe exited {result.get('exit')}")
    return out


def _imaging_pdf() -> bytes:
    content = b"BT /F1 12 Tf 72 720 Td (CT CHEST WITHOUT CONTRAST) Tj ET"
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Count 1 /Kids [3 0 R] >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    for off in offsets:
        out += b"%010d 00000 n \n" % off
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    return bytes(out)


def main() -> int:
    from backend.services import pdf_sandbox as ps
    result = run_probe(ps.BROKER_SOCKET, {"connect": _connect_targets(),
                                          "read": SECRET_PATHS + [f"/proc/{os.getpid()}/environ"],
                                          "unix_sockets": UNIX_SOCKETS + _tmp_sockets()})
    print(json.dumps(result, indent=2, sort_keys=True))
    found = problems(result, forbidden_uids=(0, os.getuid()))

    os.environ["PDF_SANDBOX_MODE"] = "broker"
    try:
        parsed = asyncio.run(ps.parse_imaging(_imaging_pdf()))
        print(f"imaging parse through the broker: study_type={parsed.get('study_type')!r}")
        if parsed.get("study_type") != "ct":
            found.append(f"imaging parse returned {parsed.get('study_type')!r}")
    except Exception as e:
        found.append(f"imaging parse through the broker failed: {type(e).__name__}: {e}")

    for p in found:
        print(f"PROBLEM: {p}")
    print("pdf sandbox: shut in" if not found else f"pdf sandbox: {len(found)} problem(s)")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
