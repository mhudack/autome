"""Fetching a URL somebody else chose.

Two routes take a URL from the caller and fetch it server-side: the book
lookup, and the Open Graph image behind a supplement's info link. Both did it
with no restriction on where the URL pointed, which made them a way to reach
anything the machine can reach — and what this machine can reach includes
localhost and the Fly private network, with the database on it (security audit
III, findings 1 and 2).

The demonstration that mattered: `http://127.0.0.1:8001/health` came back 200
through the book lookup. That is the app's own uvicorn port, which Caddy fronts
and the internet cannot touch. The private network was legible too — curl
answers `(56) Recv failure` when a TCP connection succeeds and the peer hangs
up, and `(7) Failed to connect` when nothing is listening, so the two errors
told open ports from closed ones.

So: resolve the name first, refuse anything that is not a public address, and
hand the connection the address that was checked rather than the name that was
looked up. Checking a name and then connecting to it is two lookups, and the
second one can answer differently — that is DNS rebinding, and passing the
verified IP is what closes it.

Redirects are checked the same way, one hop at a time, because a URL that
passes on submission can redirect to one that would not.
"""

from __future__ import annotations

import ipaddress
import socket
from dataclasses import dataclass
from typing import List, Tuple
from urllib.parse import urlparse, urlunparse

# Enough hops for the shorteners a book link travels through (amzn.to and
# friends), few enough that a redirect loop ends.
MAX_REDIRECTS = 5

ALLOWED_SCHEMES = ("http", "https")


class UnsafeURL(ValueError):
    """The URL is refused before any connection is made."""


@dataclass(frozen=True)
class Target:
    """A destination that has been checked: where to connect, and as whom."""
    url: str
    host: str
    port: int
    ip: str

    @property
    def resolve_arg(self) -> str:
        """`--resolve` for curl: send this name+port to this address."""
        host = f"[{self.host}]" if ":" in self.host else self.host
        ip = f"[{self.ip}]" if ":" in self.ip else self.ip
        return f"{host}:{self.port}:{ip}"


def _is_public(ip: ipaddress._BaseAddress) -> bool:
    """Public means routable on the internet and nowhere else.

    `is_private` covers RFC1918 and, for IPv6, the unique-local fc00::/7 block
    that Fly's 6PN sits inside — so `.flycast` and `.internal` names fail here
    without needing to be named. The rest are the addresses that reach this
    machine or its neighbours: loopback, link-local (169.254.169.254 included),
    multicast, and the reserved space.
    """
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return not (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def _addresses(host: str, port: int) -> List[str]:
    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        raise UnsafeURL(f"could not resolve {host}") from exc
    out, seen = [], set()
    for info in infos:
        addr = info[4][0]
        if addr not in seen:
            seen.add(addr)
            out.append(addr)
    if not out:
        raise UnsafeURL(f"could not resolve {host}")
    return out


def check(url: str) -> Target:
    """Refuse the URL, or return the checked destination to connect to.

    Every address the name resolves to has to be public, not merely the first:
    a name that answers with one public address and one private one is a name
    that reaches the private one half the time.
    """
    try:
        parsed = urlparse(url)
    except ValueError as exc:
        raise UnsafeURL("invalid URL") from exc
    if parsed.scheme.lower() not in ALLOWED_SCHEMES:
        raise UnsafeURL("only http and https URLs can be fetched")
    if parsed.username is not None or parsed.password is not None:
        raise UnsafeURL("credentials in URL are not allowed")
    raw_host = parsed.hostname
    if not raw_host:
        raise UnsafeURL("no host in URL")
    # Normalize IDN hostnames to ASCII punycode before resolving and pinning,
    # AND rebuild Target.url with that exact ASCII host so curl/libidn2 never
    # performs a conflicting IDNA-2008 conversion (e.g. 'ß') that misses
    # `--resolve`.
    try:
        ipaddress.ip_address(raw_host)
        host = raw_host
    except ValueError:
        try:
            host = raw_host.encode("idna").decode("ascii")
        except UnicodeError as exc:
            raise UnsafeURL("invalid host") from exc
    try:
        explicit_port = parsed.port
    except ValueError as exc:
        raise UnsafeURL("invalid port") from exc
    scheme = parsed.scheme.lower()
    port = explicit_port or (443 if scheme == "https" else 80)

    netloc_host = f"[{host}]" if ":" in host else host
    netloc = f"{netloc_host}:{explicit_port}" if explicit_port is not None else netloc_host
    normalized_url = urlunparse((
        scheme,
        netloc,
        parsed.path,
        parsed.params,
        parsed.query,
        parsed.fragment,
    ))

    addresses = _addresses(host, port)
    for addr in addresses:
        try:
            ip = ipaddress.ip_address(addr)
        except ValueError as exc:
            raise UnsafeURL(f"{host} resolved to something unreadable") from exc
        if not _is_public(ip):
            # Deliberately the same wording whatever the reason. The error is
            # returned to the caller, and "this is a private address" and
            # "this does not resolve" are two different answers about the
            # inside of the network.
            raise UnsafeURL("that address cannot be fetched")
    return Target(url=normalized_url, host=host, port=port, ip=addresses[0])


def check_redirect(location: str, previous: str) -> Target:
    """Check one hop, resolving a relative Location against where we were."""
    from urllib.parse import urljoin
    return check(urljoin(previous, location))
