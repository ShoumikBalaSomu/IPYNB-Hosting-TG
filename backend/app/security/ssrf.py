"""Strict SSRF validation for Git imports and outgoing webhooks with post-DNS IP filtering."""

from __future__ import annotations

from collections.abc import Callable, Sequence
import ipaddress
import re
import socket
from urllib.parse import urljoin, urlsplit

from pydantic import BaseModel

_BLOCKED_HOSTNAMES = frozenset(
    {
        "localhost",
        "localhost.localdomain",
        "ip6-localhost",
        "ip6-loopback",
        "metadata.google.internal",
        "metadata.goog",
        "metadata",
        "host.docker.internal",
        "gateway.docker.internal",
    }
)
_BLOCKED_HOST_SUFFIXES = (".localhost", ".local", ".internal", ".arpa")
_BLOCKED_NETWORKS = (
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("100.64.0.0/10"),  # CGNAT RFC 6598
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),  # Cloud metadata & link-local
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.0.0.0/24"),
    ipaddress.ip_network("192.0.2.0/24"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("198.18.0.0/15"),
    ipaddress.ip_network("198.51.100.0/24"),
    ipaddress.ip_network("203.0.113.0/24"),
    ipaddress.ip_network("224.0.0.0/4"),
    ipaddress.ip_network("240.0.0.0/4"),
    ipaddress.ip_network("::/128"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("fc00::/7"),  # IPv6 Unique Local Address (ULA)
    ipaddress.ip_network("fe80::/10"),  # IPv6 link-local
    ipaddress.ip_network("ff00::/8"),
)
_ABNORMAL_IP_HOST_RE = re.compile(r"^(0x[0-9a-f]+|0[0-7]+|\d+)$", re.IGNORECASE)


class SSRFError(ValueError):
    """Raised when a URL fails scheme, credential, hostname, or post-DNS IP SSRF policy."""


class ValidatedURL(BaseModel):
    """SSRF-verified URL and its resolved public IP addresses."""

    url: str
    scheme: str
    hostname: str
    port: int
    resolved_ips: tuple[str, ...]


DNSResolver = Callable[[str, int], Sequence[str]]


def is_blocked_ip(ip_value: str | ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Return True if an IP address is loopback, private, link-local, ULA, metadata, or non-global."""
    try:
        ip = ipaddress.ip_address(ip_value) if isinstance(ip_value, str) else ip_value
    except ValueError:
        return True

    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return is_blocked_ip(ip.ipv4_mapped)
        if ip.sixtofour is not None and is_blocked_ip(ip.sixtofour):
            return True
        if ip.teredo is not None and (is_blocked_ip(ip.teredo[0]) or is_blocked_ip(ip.teredo[1])):
            return True

    if (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
        or not ip.is_global
    ):
        return True

    return any(ip in network for network in _BLOCKED_NETWORKS)


def _default_dns_resolve(hostname: str, port: int) -> tuple[str, ...]:
    try:
        records = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise SSRFError(f"DNS resolution failed for host {hostname!r}.") from exc

    ips: list[str] = []
    for _family, _type, _proto, _canon, sockaddr in records:
        ip_str = str(sockaddr[0]).split("%", 1)[0]
        if ip_str not in ips:
            ips.append(ip_str)
    if not ips:
        raise SSRFError(f"DNS returned no addresses for host {hostname!r}.")
    return tuple(ips)


def _looks_like_obfuscated_ip(hostname: str) -> bool:
    if _ABNORMAL_IP_HOST_RE.match(hostname):
        return True
    parts = hostname.split(".")
    if len(parts) in (2, 3) and all(_ABNORMAL_IP_HOST_RE.match(p) for p in parts):
        return True
    if len(parts) == 4 and all(_ABNORMAL_IP_HOST_RE.match(p) for p in parts):
        # Reject octal/hex components such as 0177.0.0.1 or 0x7f.0.0.1
        if any(p.lower().startswith("0x") or (len(p) > 1 and p.startswith("0")) for p in parts):
            return True
    return False


def validate_ssrf_url(
    url: str,
    *,
    allow_http: bool = False,
    allowed_schemes: Sequence[str] | None = None,
    allowed_ports: Sequence[int] | None = (80, 443),
    allowed_domains: Sequence[str] | None = None,
    dns_resolver: DNSResolver | None = None,
) -> ValidatedURL:
    """Validate an outbound URL against scheme, credential, hostname, DNS, and private-IP rules."""
    if not isinstance(url, str) or not url.strip():
        raise SSRFError("URL must be a non-empty string.")
    cleaned = url.strip()
    if any(ch.isspace() or ord(ch) < 32 or ch == "\\" for ch in cleaned):
        raise SSRFError("URL contains disallowed whitespace, control characters, or backslashes.")

    parsed = urlsplit(cleaned)
    scheme = parsed.scheme.lower()
    permitted_schemes = (
        tuple(s.lower() for s in allowed_schemes)
        if allowed_schemes is not None
        else (("https", "http") if allow_http else ("https",))
    )
    if scheme not in permitted_schemes:
        raise SSRFError(f"URL scheme {scheme!r} is not allowed; permitted: {permitted_schemes}.")

    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise SSRFError("Credential-bearing URLs (user:pass@host) are blocked.")

    hostname = (parsed.hostname or "").rstrip(".").lower()
    if not hostname:
        raise SSRFError("URL must contain a valid hostname.")

    if hostname in _BLOCKED_HOSTNAMES or hostname.endswith(_BLOCKED_HOST_SUFFIXES):
        raise SSRFError(f"Target host {hostname!r} is an internal/reserved hostname.")

    if _looks_like_obfuscated_ip(hostname):
        raise SSRFError(f"Obfuscated numeric/octal/hex IP host {hostname!r} is blocked.")

    try:
        port = parsed.port if parsed.port is not None else (443 if scheme == "https" else 80)
    except ValueError as exc:
        raise SSRFError("URL contains an invalid port.") from exc

    if allowed_ports is not None and port not in allowed_ports:
        raise SSRFError(f"Target port {port} is not in allowed ports {tuple(allowed_ports)}.")

    if allowed_domains is not None:
        normalized_domains = tuple(d.lower().lstrip(".") for d in allowed_domains)
        if not any(hostname == dom or hostname.endswith(f".{dom}") for dom in normalized_domains):
            raise SSRFError(f"Host {hostname!r} is outside permitted domain allowlist.")

    # Direct IP literal check before DNS lookup
    try:
        literal_ip = ipaddress.ip_address(hostname)
    except ValueError:
        literal_ip = None

    if literal_ip is not None:
        if is_blocked_ip(literal_ip):
            raise SSRFError(f"Direct IP target {hostname} falls inside a blocked/non-public range.")
        resolved = (str(literal_ip),)
    else:
        resolver = dns_resolver or _default_dns_resolve
        resolved_seq = tuple(resolver(hostname, port))
        if not resolved_seq:
            raise SSRFError(f"Host {hostname!r} resolved to zero IP addresses.")
        for ip_str in resolved_seq:
            if is_blocked_ip(ip_str):
                raise SSRFError(
                    f"Host {hostname!r} resolved to blocked non-public address {ip_str!r}."
                )
        resolved = resolved_seq

    return ValidatedURL(
        url=cleaned,
        scheme=scheme,
        hostname=hostname,
        port=port,
        resolved_ips=resolved,
    )


def validate_git_url(
    url: str,
    *,
    allow_http: bool = False,
    dns_resolver: DNSResolver | None = None,
) -> ValidatedURL:
    """Validate an external Git repository URL against SSRF and credential smuggling."""
    return validate_ssrf_url(
        url,
        allow_http=allow_http,
        allowed_schemes=("https", "http") if allow_http else ("https",),
        allowed_ports=(80, 443) if allow_http else (443,),
        dns_resolver=dns_resolver,
    )


def validate_webhook_url(
    url: str,
    *,
    allow_http: bool = False,
    dns_resolver: DNSResolver | None = None,
) -> ValidatedURL:
    """Validate an outgoing webhook destination URL against SSRF and internal metadata targets."""
    return validate_ssrf_url(
        url,
        allow_http=allow_http,
        allowed_schemes=("https", "http") if allow_http else ("https",),
        allowed_ports=(80, 443) if allow_http else (443,),
        dns_resolver=dns_resolver,
    )


def validate_http_redirect(
    location_url: str,
    *,
    base_url: str,
    allow_http: bool = False,
    dns_resolver: DNSResolver | None = None,
) -> ValidatedURL:
    """Resolve a relative or absolute redirect Location header and validate it against SSRF rules."""
    resolved_target = urljoin(base_url, location_url)
    return validate_ssrf_url(
        resolved_target,
        allow_http=allow_http,
        dns_resolver=dns_resolver,
    )
