"""STUN (RFC 5389) responder for the node's QUIC/UDP listener.

A peer needs the server-reflexive address of the UDP socket it will punch from
*before* it has a QUIC connection, so the node answers an unauthenticated
binding request on the same UDP port it serves QUIC on. The answer reveals only
the sender's own endpoint (no auth, no ``FINGERPRINT``/``MESSAGE-INTEGRITY`` per
the protocol spec), and it is bounded by a per-source token bucket because an
unauthenticated UDP request/reply pair is an amplification surface.

Nothing here allocates per-request state beyond the fixed-size answer, and
nothing touches aioquic: the QUIC listener answers STUN one layer above the
per-connection protocol (see ``hsync_rendezvous.transport.quic``).

Consumers: ``hsync-rendezvous`` (QUIC/UDP listener), tests.
"""

from __future__ import annotations

from typing import cast

from hsync_common.stun import STUN_HEADER_BYTES
from hsync_common.stun import binding_response as _binding_response
from hsync_common.stun import is_binding_request as _is_binding_request

from hsync_rendezvous.core.diagnostics import debug_event
from hsync_rendezvous.core.limits import (
    STUN_BURST_PER_IP,
    STUN_MAX_REQUEST_BYTES,
    STUN_MAX_TRACKED_IPS,
    STUN_RATE_PER_SECOND,
)
from hsync_rendezvous.core.ratelimit import TokenBucketLimiter
from hsync_rendezvous.core.source import source_key
from hsync_rendezvous.protocol.streams import Address, DatagramSender

__all__ = [
    "STUN_HEADER_BYTES",
    "StunResponder",
    "build_binding_response",
    "is_binding_request",
]


def is_binding_request(data: bytes) -> bool:
    """Whether *data* is one binding request, within the node's size bound.

    The wire rules live in ``hsync_common.stun`` (shared with the client); this
    wrapper applies the node's own :data:`STUN_MAX_REQUEST_BYTES`.
    """
    return bool(_is_binding_request(data, max_request_bytes=STUN_MAX_REQUEST_BYTES))


def build_binding_response(data: bytes, host: str, port: int) -> bytes | None:
    """The ``XOR-MAPPED-ADDRESS`` answer for a binding request, or ``None``.

    ``host``/``port`` are the datagram's source endpoint: the answer is the
    peer's server-reflexive view of its own socket.
    """
    return cast(
        bytes | None,
        _binding_response(data, host, port, max_request_bytes=STUN_MAX_REQUEST_BYTES),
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

    def handle(self, data: bytes, addr: Address, transport: DatagramSender | None) -> bool:
        """Answer a binding request; return whether the datagram was STUN."""
        if not is_binding_request(data):
            return False
        source = str(addr[0])
        if not self._requests.allow(source_key(source)):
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
