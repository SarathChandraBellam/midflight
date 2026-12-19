"""Checks that a URL is safe for the server to open.

The server opens pages on its own network, so it refuses addresses that point
inside that network, such as localhost, private ranges and cloud metadata.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from urllib.parse import urlsplit


class BlockedURLError(ValueError):
    """Raised for a URL the server won't open."""


def _is_public(ip: str) -> bool:
    addr = ipaddress.ip_address(ip)
    return addr.is_global and not addr.is_multicast


async def check_public_url(url: str) -> str:
    """Return the URL if it is http(s) and every address its host resolves to is public."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise BlockedURLError(f"Only http and https addresses are allowed: {url}")
    if parts.username or parts.password:
        raise BlockedURLError("Addresses with a user name or password aren't allowed.")
    host = parts.hostname
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(
            host, parts.port or (443 if parts.scheme == "https" else 80), type=socket.SOCK_STREAM
        )
    except socket.gaierror as exc:
        raise BlockedURLError(f"Couldn't find the host {host}.") from exc
    addresses = {str(info[4][0]) for info in infos}
    if not addresses or not all(_is_public(a) for a in addresses):
        raise BlockedURLError(f"{host} points to a private or reserved address.")
    return url
