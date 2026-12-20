"""Transport-agnostic ``rdv/1`` session loop.

One request loop shared by the QUIC stream path and the TLS/TCP connection path;
keeping it single is what stops the two transports from drifting. The relay
hand-off (the point where the bytes stop being NDJSON and become an opaque pipe)
is handled here so both transports behave identically.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable

from hsync_common.protocol.rendezvous import BucketProto

from hsync_rendezvous.core.diagnostics import debug_enabled, debug_event, error_event
from hsync_rendezvous.core.handler import RendezvousHandler
from hsync_rendezvous.core.limits import FRAME_READ_TIMEOUT, MAX_FRAME_BYTES, SESSION_TIMEOUT
from hsync_rendezvous.core.relay import PrefixedReader, RelayHandoff
from hsync_rendezvous.protocol.framing import FrameTooLarge, read_ndjson
from hsync_rendezvous.protocol.streams import AdmissionHandle, ByteReader, ByteWriter

__all__ = ["serve_rdv_session"]


async def serve_rdv_session(
    *,
    handler: RendezvousHandler,
    reader: ByteReader,
    writer: ByteWriter,
    peer_ip: str,
    peer_port: int,
    proto: BucketProto,
    idle_timeout: float | None = None,
    admission: AdmissionHandle | None = None,
    on_relay_handoff: Callable[[], None] | None = None,
    session_timeout: float | None = SESSION_TIMEOUT,
    frame_timeout: float | None = FRAME_READ_TIMEOUT,
) -> None:
    """Run one ``rdv/1`` request loop over a byte stream.

    Transport-agnostic: the QUIC listener calls this once per bidirectional
    stream (no idle timer, no admission handle), the TLS/TCP connection once per
    connection (``idle_timeout`` reaps a silent peer and ``admission`` is the
    connection's handle, returned to the relay once an ``relay_attach`` matches).
    ``session_timeout`` bounds the whole request phase (reads and response
    writes) and ``frame_timeout`` each frame's read, on both transports.
    On a ``RelayHandoff`` the same reader/writer are handed to the relay —
    ``pending`` bytes already read past the handshake newline included — and this
    loop returns; the caller owns the transport teardown. The relay is outside
    the session deadline: it has its own idle timeout and quotas.
    """
    peer = f"{peer_ip}:{peer_port}"
    pending = bytearray()
    loop = asyncio.get_running_loop()
    deadline = None if session_timeout is None else loop.time() + session_timeout
    scope = asyncio.timeout_at(deadline)
    try:
        try:
            async with scope:
                handoff = await _serve_frames(
                    handler=handler,
                    reader=reader,
                    writer=writer,
                    pending=pending,
                    peer_ip=peer_ip,
                    peer_port=peer_port,
                    proto=proto,
                    idle_timeout=idle_timeout,
                    frame_timeout=frame_timeout,
                )
        except TimeoutError:
            if not scope.expired():
                raise
            handler.note_drop("session_timeout")
            debug_event("drop session-timeout", peer=peer)
            return
        if handoff is None:
            return  # EOF (client closes first) or an idle/frame timeout
        # The relay takes the connection/stream over: from here on the bytes
        # are opaque TLS, so the NDJSON loop must never consume them.
        # ``pending`` may already hold the first opaque bytes.
        if on_relay_handoff is not None:
            on_relay_handoff()
        stream_reader: ByteReader = reader
        if pending:
            stream_reader = PrefixedReader(bytes(pending), reader)
            pending.clear()
        await handler.relay.run(
            handoff,
            reader=stream_reader,
            writer=writer,
            peer_ip=peer_ip,
            admission=admission,
        )
    except FrameTooLarge:
        handler.note_drop("oversized_frame")
        debug_event("drop oversized-frame", peer=peer)
        return  # oversized frame: refuse and close the session silently
    except asyncio.CancelledError:
        # Cancellation is control flow, not a session failure: re-raise so the
        # owning task is really cancelled. The caller still tears the transport
        # down (QUIC stream task, or RendezvousTcpProtocol._handshake's finally).
        raise
    except (ConnectionError, TimeoutError, OSError):
        return
    except Exception as exc:
        # Unexpected failure in one session: the listener and every other session
        # stay up (isolation), but the operator must still see it — the always-on
        # error channel carries the exception CLASS only, no peer identity.
        error_event("session failed", exc=type(exc).__name__)
        if debug_enabled():
            # The opt-in peer-aware channel gets the exception detail too: it may
            # name the failing input, which is exactly what --debug is for.
            debug_event("session failure detail", exc=type(exc).__name__, error=repr(exc))


async def _serve_frames(
    *,
    handler: RendezvousHandler,
    reader: ByteReader,
    writer: ByteWriter,
    pending: bytearray,
    peer_ip: str,
    peer_port: int,
    proto: BucketProto,
    idle_timeout: float | None,
    frame_timeout: float | None,
) -> RelayHandoff | None:
    """Answer NDJSON frames until EOF/timeout (``None``) or a relay hand-off."""
    while True:
        raw = await read_ndjson(
            reader,
            pending,
            max_bytes=MAX_FRAME_BYTES,
            idle_timeout=idle_timeout,
            frame_timeout=frame_timeout,
        )
        if raw is None:
            return None
        response = handler.handle(raw, peer_ip=peer_ip, peer_port=peer_port, proto=proto)
        if isinstance(response, RelayHandoff):
            return response
        if response is not None:
            writer.write(response + b"\n")
            await writer.drain()
