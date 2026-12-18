"""The addresses a caller-supplied URL is not allowed to reach.

Security audit III, findings 1 and 2. `POST /api/books/lookup` fetched
whatever URL it was given, and `http://127.0.0.1:8001/health` — the app's own
uvicorn port, which Caddy fronts and the internet cannot reach — came back
200 through it. curl's error codes did the rest: (56) when a TCP connection
succeeded and the peer hung up, (7) when nothing was listening, which tells
open ports from closed ones across the Fly private network.

`python backend/services/test_safe_fetch.py`.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))
os.environ.setdefault("DATABASE_URL", "postgresql://unused:unused@127.0.0.1:1/unused")

from backend.services import safe_fetch  # noqa: E402
from backend.services.safe_fetch import UnsafeURL, check  # noqa: E402


def _refuses(url, why):
    try:
        check(url)
    except UnsafeURL:
        return
    raise AssertionError(f"{why}: {url} was allowed")


# ── the addresses the audit actually reached ────────────────────────────────

def test_loopback_is_refused():
    """The one that came back 200: the app's own port."""
    _refuses("http://127.0.0.1:8001/health", "loopback")
    _refuses("http://localhost:8001/health", "loopback by name")
    _refuses("http://[::1]:8001/", "loopback v6")


def test_link_local_metadata_is_refused():
    _refuses("http://169.254.169.254/", "link-local")


def test_private_ranges_are_refused():
    for addr in ("http://10.0.0.1/", "http://192.168.1.1/", "http://172.16.0.1/"):
        _refuses(addr, "RFC1918")


def test_the_fly_private_network_is_refused(monkeypatch=None):
    """`.flycast` and `.internal` resolve into fc00::/7, which is_private covers.

    Resolution is stubbed so this holds off the Fly network too — the point is
    the judgement about the address, not whether DNS answers here.
    """
    real = safe_fetch._addresses
    safe_fetch._addresses = lambda host, port: ["fdaa:41:f612:a7b::2"]
    try:
        _refuses("http://fulldna-db.flycast:5432/", "Fly 6PN")
        _refuses("http://marketintel.internal/", "Fly internal")
    finally:
        safe_fetch._addresses = real


def test_a_public_address_is_allowed():
    real = safe_fetch._addresses
    safe_fetch._addresses = lambda host, port: ["93.184.216.34"]
    try:
        t = check("https://example.com/book/1")
        assert t.host == "example.com" and t.port == 443
        assert t.ip == "93.184.216.34"
        assert t.resolve_arg == "example.com:443:93.184.216.34"
    finally:
        safe_fetch._addresses = real


# ── the ways round it ───────────────────────────────────────────────────────

def test_a_name_that_resolves_to_both_is_refused():
    """One public answer and one private one still reaches the private one."""
    real = safe_fetch._addresses
    safe_fetch._addresses = lambda host, port: ["93.184.216.34", "127.0.0.1"]
    try:
        _refuses("http://split-horizon.example/", "mixed resolution")
    finally:
        safe_fetch._addresses = real


def test_the_connection_is_pinned_to_the_address_that_was_checked():
    """Checking a name and then connecting to it is two lookups.

    The second can answer differently — that is DNS rebinding. Callers get an
    IP and are expected to connect to it, which is what `resolve_arg` is for.
    """
    real = safe_fetch._addresses
    safe_fetch._addresses = lambda host, port: ["93.184.216.34"]
    try:
        assert check("http://example.com/").ip == "93.184.216.34"
    finally:
        safe_fetch._addresses = real


def test_non_http_schemes_are_refused():
    for url in ("file:///etc/passwd", "gopher://x/", "ftp://x/",
                "data:text/html,hi"):
        _refuses(url, "scheme")


def test_the_refusal_does_not_say_why():
    """The message is returned to the caller; it must not describe the network."""
    for url in ("http://127.0.0.1/", "http://10.0.0.1/", "http://169.254.169.254/"):
        try:
            check(url)
        except UnsafeURL as e:
            assert str(e) == "that address cannot be fetched", str(e)


def test_a_redirect_is_checked_against_where_it_came_from():
    real = safe_fetch._addresses
    safe_fetch._addresses = lambda host, port: (
        ["127.0.0.1"] if host == "evil.example" else ["93.184.216.34"])
    try:
        # relative hop stays on the public host
        t = safe_fetch.check_redirect("/next", "https://example.com/first")
        assert t.host == "example.com"
        # absolute hop to a loopback host is refused
        try:
            safe_fetch.check_redirect("http://evil.example/", "https://example.com/")
            raise AssertionError("redirect to a private address was allowed")
        except UnsafeURL:
            pass
    finally:
        safe_fetch._addresses = real


def _run():
    tests = [v for k, v in sorted(globals().items())
             if k.startswith("test_") and callable(v)]
    failed = 0
    for t in tests:
        try:
            t()
            print(f"  ok   {t.__name__}")
        except Exception as e:
            failed += 1
            print(f"  FAIL {t.__name__}: {e}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_run())
