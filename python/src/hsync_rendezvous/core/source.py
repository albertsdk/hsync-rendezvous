"""Accounting key of a peer source address.

Every per-source budget (connection admission, request rate limits, relay
sessions, STUN replies) keys on :func:`source_key`, never on the raw address.
An IPv6 end site is routinely delegated at least a /64 and a host can pick any
address inside it (privacy addresses, RFC 8981), so a per-address key would let
one host mint a fresh budget per address. Record ownership is NOT an accounting
key: it stays bound to the exact observed address.
"""

from __future__ import annotations

import functools
import ipaddress

__all__ = ["IPV6_SOURCE_PREFIX", "source_key"]

IPV6_SOURCE_PREFIX = 64


@functools.lru_cache(maxsize=4096)
def source_key(ip: str) -> str:
    """Budget key for ``ip``: the IPv4 address, or the IPv6 /64 network.

    An IPv4-mapped IPv6 address (``::ffff:a.b.c.d``, a dual-stack socket) is the
    IPv4 source it carries. A value that is not an IP literal is returned as is.
    """
    try:
        address = ipaddress.ip_address(ip.split("%", 1)[0])
    except ValueError:
        return ip
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None:
            return str(address.ipv4_mapped)
        network = ipaddress.IPv6Network((address, IPV6_SOURCE_PREFIX), strict=False)
        return str(network)
    return str(address)
