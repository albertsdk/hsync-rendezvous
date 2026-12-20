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
from pydantic import TypeAdapter, ValidationError

from hsync_rendezvous.protocol.streams import ByteWriter

# Typed view of the shared reply adapter (hsync-common ships no type stubs).
_REPLY_SERIALIZER: TypeAdapter[Any] = RDV_REPLY_ADAPTER

__all__ = [
    "close_writer",
    "error_frame",
    "incoming_frame",
    "is_ping",
    "listening_frame",
    "ok_frame",
    "refuse",
    "terminate",
]


def terminate(payload: bytes) -> bytes:
    """Terminate one serialized frame the way ``rdv/1`` NDJSON expects."""
    return payload + b"\n"


async def refuse(writer: ByteWriter, error: RdvError) -> None:
    """Write a ``relay_error`` line and close the stream."""
    try:
        writer.write(terminate(error_frame(error)))
        await writer.drain()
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


def listening_frame(*, ttl: int) -> bytes:
    return _REPLY_SERIALIZER.dump_json(
        RdvRelayListening(protocol_version=PROTOCOL_VERSION_RDV, type="relay_listening", ttl=ttl)
    )


def incoming_frame(*, relay_id: str, cid: str, expires_in: int) -> bytes:
    return _REPLY_SERIALIZER.dump_json(
        RdvRelayIncoming(
            protocol_version=PROTOCOL_VERSION_RDV,
            type="relay_incoming",
            relay_id=relay_id,
            cid=cid,
            expires_in=expires_in,
        )
    )


def ok_frame(relay_id: str) -> bytes:
    return _REPLY_SERIALIZER.dump_json(
        RdvRelayOk(protocol_version=PROTOCOL_VERSION_RDV, type="relay_ok", relay_id=relay_id)
    )


def error_frame(error: RdvError, retry_after: int | None = None) -> bytes:
    """Serialize one uniform refusal (never a bucket-existence oracle)."""
    return _REPLY_SERIALIZER.dump_json(
        RdvRelayError(
            protocol_version=PROTOCOL_VERSION_RDV,
            type="relay_error",
            error=error,
            retry_after=retry_after,
        )
    )
