"""Allowlisting HTTPS CONNECT egress proxy for sandbox GitHub checkout only.

Blocks non-CONNECT methods, non-443 ports, unapproved destinations, loopback,
RFC1918 private ranges, CGNAT, link-local / cloud metadata (169.254.169.254),
and DNS responses resolving to non-global IP addresses.
"""

from __future__ import annotations

import ipaddress
import os
import select
import socket
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

ALLOWED_HOSTS: frozenset[str] = frozenset(
    h.strip().lower()
    for h in os.environ.get(
        "CARETAKER_EGRESS_ALLOW_HOSTS",
        "github.com,codeload.github.com,objects.githubusercontent.com",
    ).split(",")
    if h.strip()
)
ALLOWED_PORT = 443
CGNAT_NET = ipaddress.IPv4Network("100.64.0.0/10")


def is_globally_routable_ip(ip_str: str) -> bool:
    """Return True only for public globally-routable unicast IPs."""
    ip = ipaddress.ip_address(ip_str.strip())
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    ):
        return False
    if isinstance(ip, ipaddress.IPv4Address) and ip in CGNAT_NET:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.is_site_local:
        return False
    return ip.is_global


def resolve_and_validate_target(host: str, port: int) -> list[tuple[Any, Any]]:
    """Validate host allowlist, port, and every resolved IP before opening TCP."""
    normalized = host.strip().lower().rstrip(".")
    if port != ALLOWED_PORT or normalized not in ALLOWED_HOSTS:
        raise PermissionError(f"Blocked egress target: {normalized}:{port}")

    infos = socket.getaddrinfo(normalized, port, type=socket.SOCK_STREAM)
    if not infos:
        raise PermissionError(f"No DNS records resolved for {normalized}")
    validated: list[tuple[Any, Any]] = []
    for family, socktype, proto, _, sockaddr in infos:
        addr = str(sockaddr[0])
        if not is_globally_routable_ip(addr):
            raise PermissionError(f"Blocked non-public resolved IP for {normalized}: {addr}")
        validated.append(((family, socktype, proto), sockaddr))
    return validated


class EgressConnectHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 30

    def log_message(self, format: str, *args: object) -> None:
        return

    def do_CONNECT(self) -> None:
        target = self.path.strip()
        host, sep, port_str = target.rpartition(":")
        if not sep or not host or not port_str.isdigit():
            self.send_error(400, "Malformed CONNECT authority")
            return
        host = host.strip("[]")
        port = int(port_str)
        try:
            targets = resolve_and_validate_target(host, port)
        except PermissionError as exc:
            self.send_error(403, str(exc))
            return
        except OSError:
            self.send_error(502, "DNS resolution failed")
            return

        upstream: socket.socket | None = None
        for (family, socktype, proto), sockaddr in targets:
            try:
                sock = socket.socket(family, socktype, proto)
                sock.settimeout(15)
                sock.connect(sockaddr)
                upstream = sock
                break
            except OSError:
                continue

        if upstream is None:
            self.send_error(502, "Unable to connect to approved GitHub endpoint")
            return

        try:
            self.send_response(200, "Connection Established")
            self.end_headers()
            self._tunnel(self.connection, upstream)
        finally:
            upstream.close()

    def _tunnel(self, client_sock: socket.socket, upstream: socket.socket) -> None:
        sockets = [client_sock, upstream]
        while True:
            readable, _, exceptional = select.select(sockets, [], sockets, 30.0)
            if exceptional or not readable:
                break
            for s in readable:
                data = s.recv(65536)
                if not data:
                    return
                peer = upstream if s is client_sock else client_sock
                peer.sendall(data)

    def _reject_plain_http(self) -> None:
        self.send_error(405, "Only HTTPS CONNECT tunneling to approved GitHub hosts is allowed")

    do_GET = do_POST = do_PUT = do_DELETE = do_HEAD = do_OPTIONS = _reject_plain_http


def main() -> None:
    bind_host = os.environ.get("CARETAKER_EGRESS_BIND", "127.0.0.1")
    bind_port = int(os.environ.get("CARETAKER_EGRESS_PORT", "3128"))
    server = ThreadingHTTPServer((bind_host, bind_port), EgressConnectHandler)
    server.daemon_threads = True
    server.serve_forever()


if __name__ == "__main__":
    main()
