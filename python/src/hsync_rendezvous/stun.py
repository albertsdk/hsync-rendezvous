"""STUN (RFC 5389) responder for the node's QUIC/UDP listener.

A peer needs the server-reflexive address of the UDP socket it will punch from
*before* it has a QUIC connection, so the node answers an unauthenticated
binding request on the same UDP port it serves QUIC on. The answer reveals only
the sender's own endpoint (no auth, no ``FINGERPRINT``/``MESSAGE-INTEGRITY`` per
the protocol spec), and it is bounded by a per-source token bucket because an
unauthenticated UDP request/reply pair is an amplification surface.

Nothing here allocates per-request state beyond the fixed-size answer, and
nothing touches aioquic: the QUIC listener answers STUN one layer above the
per-connection protocol (see ``hsync_rendezvous.quic``).

Consumers: ``hsync-rendezvous`` (QUIC/UDP listener), tests.
"""

from __future__ import annotations

import struct
from ipaddress import IPv4Address, IPv6Address, ip_address
from typing import Any

from hsync_rendezvous.diagnostics import debug_event
from hsync_rendezvous.limits import (
    STUN_BURST_PER_IP,
    STUN_MAX_REQUEST_BYTES,
    STUN_MAX_TRACKED_IPS,
    STUN_RATE_PER_SECOND,
)
from hsync_rendezvous.ratelimit import TokenBucketLimiter

__all__ = [
    "STUN_HEADER_BYTES",
    "StunResponder",
    "build_binding_response",
    "is_binding_request",
]

STUN_HEADER_BYTES = 20
_MAGIC_COOKIE = b"\x21\x12\xa4\x42"
_MAGIC_COOKIE_UINT = 0x2112A442
_BINDING_REQUEST = b"\x00\x01"
_BINDING_SUCCESS = 0x0101
_ATTR_XOR_MAPPED_ADDRESS = 0x0020
_ATTR_ALIGN = 4
_FAMILY_IPV4 = 0x01
_FAMILY_IPV6 = 0x02


def is_binding_request(data: bytes) -> bool:
    """Whether *data* is exactly one RFC 5389 binding request.

    The check is deliberately strict — type, magic cookie, an attribute length
    that is a multiple of four, a bounded size, and no trailing bytes — so a
    malformed datagram is either a QUIC packet (handed to aioquic) or dropped,
    never answered from an unverified header.
    """
    if len(data) < STUN_HEADER_BYTES:
        return False
    if data[0:2] != _BINDING_REQUEST or data[4:8] != _MAGIC_COOKIE:
        return False
    declared = int.from_bytes(data[2:4], "big")
    if declared % _ATTR_ALIGN or declared > STUN_MAX_REQUEST_BYTES:
        return False
    return len(data) == STUN_HEADER_BYTES + declared


def build_binding_response(data: bytes, host: str, port: int) -> bytes | None:
    """The ``XOR-MAPPED-ADDRESS`` success response for a binding request.

    ``host``/``port`` are the datagram's source endpoint (the peer's
    server-reflexive view of its own socket). Returns ``None`` when *data* is not
    a binding request or the source is not a usable unicast endpoint.
    """
    if not is_binding_request(data):
        return None
    try:
        address = ip_address(host.split("%", 1)[0])
    except ValueError:
        return None
    if isinstance(address, IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    if not 0 < port <= 65535:
        return None
    transaction_id = data[8:STUN_HEADER_BYTES]
    family, x_address = _xor_address(address, transaction_id)
    x_port = port ^ (_MAGIC_COOKIE_UINT >> 16)
    value = struct.pack("!BBH", 0, family, x_port) + x_address
    attribute = struct.pack("!HH", _ATTR_XOR_MAPPED_ADDRESS, len(value)) + value
    header = struct.pack("!HH", _BINDING_SUCCESS, len(attribute)) + _MAGIC_COOKIE
    return header + transaction_id + attribute


def _xor_address(address: IPv4Address | IPv6Address, transaction_id: bytes) -> tuple[int, bytes]:
    """The family byte and the XOR-obfuscated address (RFC 5389 §15.2)."""
    if isinstance(address, IPv4Address):
        return _FAMILY_IPV4, (int(address) ^ _MAGIC_COOKIE_UINT).to_bytes(4, "big")
    key = _MAGIC_COOKIE + transaction_id
    return (
        _FAMILY_IPV6,
        bytes(byte ^ mask for byte, mask in zip(address.packed, key, strict=True)),
    )


class StunResponder:
    """Answer binding requests on one QUIC/UDP socket, bounded per source.

    ``handle`` is called in front of aioquic for every datagram: it returns
    ``True`` when the datagram was STUN (answered or dropped because the source
    is over budget) and ``False`` when it belongs to the QUIC listener.
    """

    def __init__(
        self,
        *,
        rate: float = STUN_RATE_PER_SECOND,
        burst: int = STUN_BURST_PER_IP,
        max_sources: int = STUN_MAX_TRACKED_IPS,
    ) -> None:
        self._requests = TokenBucketLimiter(
            capacity=burst, refill=rate, window=1.0, max_keys=max_sources
        )
        self.answered = 0
        self.dropped = 0

    def handle(self, data: bytes, addr: Any, transport: Any) -> bool:
        """Answer a binding request; return whether the datagram was STUN."""
        if not is_binding_request(data):
            return False
        source = str(addr[0])
        if not self._requests.allow(source):
            self.dropped += 1
            debug_event("stun refused rate", peer=source)
            return True
        response = build_binding_response(data, source, int(addr[1]))
        if response is None:
            self.dropped += 1
            return True
        if transport is not None:
            transport.sendto(response, addr)
        self.answered += 1
        return True
