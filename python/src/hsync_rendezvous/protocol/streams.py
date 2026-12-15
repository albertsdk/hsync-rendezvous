"""Structural types for the byte streams and datagrams used by the transports.

The rendezvous core is transport-agnostic: the same session/relay code runs over
an ``asyncio`` stream, a QUIC stream and a TLS/TCP connection. These protocols
describe only the surface that code actually uses, so the adapters stay
checkable without importing the concrete aioquic/asyncio classes.
"""

from __future__ import annotations

from typing import Protocol

__all__ = [
    "Address",
    "AdmissionHandle",
    "ByteReader",
    "ByteWriter",
    "DatagramSender",
]

# UDP addresses are 2-tuples for IPv4 and 4-tuples for IPv6. Callers only read
# the host and port, which are the first two members in both forms.
type Address = tuple[str, int] | tuple[str, int, int, int]


class ByteReader(Protocol):
    """The read side of an async byte stream."""

    async def read(self, size: int = -1) -> bytes:
        """Read up to *size* bytes; ``-1`` reads until EOF."""
        ...


class ByteWriter(Protocol):
    """The write side of an async byte stream."""

    def write(self, data: bytes) -> None:
        """Queue *data* for writing."""
        ...

    async def drain(self) -> None:
        """Wait until the transport accepts more data."""
        ...

    def close(self) -> None:
        """Close the stream."""
        ...

    def is_closing(self) -> bool:
        """Whether the stream is already closing."""
        ...


class AdmissionHandle(Protocol):
    """A transport admission slot that a matched relay attach can return."""

    def exempt(self) -> None:
        """Release the generic admission; idempotent."""
        ...


class DatagramSender(Protocol):
    """The datagram send surface used by the STUN responder."""

    def sendto(self, data: bytes, addr: Address) -> None:
        """Send one datagram to *addr*."""
        ...
