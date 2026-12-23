"""Serialization of the ``rdv/1`` relay control frames.

Serialized from the shared ``hsync_common.protocol.rendezvous`` models; kept
separate from the registry so the byte layout and the pairing/pump logic can
change independently.
"""

from __future__ import annotations

from typing import Any

from hsync_common.protocol.rendezvous import (
    PROTOCOL_VERSION_RDV,
    RDV_FRAME_ADAPTER,
    RDV_REPLY_ADAPTER,
    RdvError,
    RdvRelayError,
    RdvRelayIncoming,
    RdvRelayListening,
    RdvRelayOk,
    RdvRelayPing,
)
from hsync_common.streams import close_writer
from pydantic import BaseModel, TypeAdapter, ValidationError

from hsync_rendezvous.protocol.streams import ByteWriter

# Typed view of the shared reply adapter (hsync-common ships no type stubs).
_REPLY_SERIALIZER: TypeAdapter[Any] = RDV_REPLY_ADAPTER

__all__ = [
    "error_frame",
    "incoming_line",
    "is_ping",
    "listening_line",
    "ok_line",
    "refuse",
    "write_line",
]


def _dump(model: type[BaseModel], frame_type: str, **fields: Any) -> bytes:
    """Serialize one relay reply frame of ``frame_type`` (no line terminator)."""
    return _REPLY_SERIALIZER.dump_json(
        model(protocol_version=PROTOCOL_VERSION_RDV, type=frame_type, **fields)
    )


async def write_line(writer: ByteWriter, line: bytes) -> None:
    """Write one terminated control line and flush it."""
    writer.write(line)
    await writer.drain()


async def refuse(writer: ByteWriter, error: RdvError) -> None:
    """Write a ``relay_error`` line and close the stream."""
    try:
        await write_line(writer, error_frame(error) + b"\n")
    except (ConnectionError, TimeoutError, OSError):
        pass
    close_writer(writer)


def is_ping(raw: bytes, cid: str, bucket: str) -> bool:
    """Whether ``raw`` is a ``relay_ping`` for this listener (never logged).

    Only a wire-validation failure is a "not a ping"; any other exception is a
    programming error and must stay visible instead of being folded into a
    silent False.
    """
    try:
        frame = RDV_FRAME_ADAPTER.validate_json(raw)
    except ValidationError:
        return False
    return isinstance(frame, RdvRelayPing) and frame.cid == cid and frame.bucket == bucket


def listening_line(*, ttl: int) -> bytes:
    return _dump(RdvRelayListening, "relay_listening", ttl=ttl) + b"\n"


def incoming_line(*, relay_id: str, cid: str, expires_in: int) -> bytes:
    return (
        _dump(RdvRelayIncoming, "relay_incoming", relay_id=relay_id, cid=cid, expires_in=expires_in)
        + b"\n"
    )


def ok_line(relay_id: str) -> bytes:
    return _dump(RdvRelayOk, "relay_ok", relay_id=relay_id) + b"\n"


def error_frame(error: RdvError, retry_after: int | None = None) -> bytes:
    """Serialize one uniform refusal (never a bucket-existence oracle).

    Unterminated: the handler's request/response path frames it itself.
    """
    return _dump(RdvRelayError, "relay_error", error=error, retry_after=retry_after)
