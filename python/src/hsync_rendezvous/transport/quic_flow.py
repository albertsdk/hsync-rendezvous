"""Byte streams over aioquic with memory bounded by what the application reads.

aioquic's own asyncio streams cannot bound memory: it raises the flow-control
limits as soon as bytes arrive, buffers them in an unbounded reader and never
pauses a writer. :class:`QuicStream` keeps both directions bounded instead:

* receive credit follows what the application has **read**, at most ``window``
  unread bytes per stream and ``MAX_DATA_BYTES`` per connection;
* ``drain()`` waits while more than ``MAX_SEND_BUFFER_BYTES`` written bytes are
  unacknowledged by the peer;
* ``close()`` also stops the peer's sending part, and nothing received
  afterwards is kept.

aioquic has no public API for receive credit or for the send backlog, so
:class:`QuicFlowControl` and :func:`unacknowledged_bytes` reach into private
fields. They are the only code that does, and ``tests/test_quic_bounds.py``
fails when those fields change shape.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from typing import Any

from aioquic.quic.connection import QuicConnection, stream_is_unidirectional

from hsync_rendezvous.core.limits import (
    MAX_DATA_BYTES,
    MAX_SEND_BUFFER_BYTES,
    MAX_STREAM_DATA_BYTES,
    STREAM_LINGER_TIMEOUT,
)

__all__ = ["QuicFlowControl", "QuicStream", "unacknowledged_bytes"]


def unacknowledged_bytes(quic: QuicConnection, stream_id: int) -> int:
    """Bytes written on a stream that the peer has not acknowledged yet."""
    stream = quic._streams.get(stream_id)
    if stream is None:
        return 0
    return int(stream.sender._buffer_stop - stream.sender._buffer_start)


class QuicFlowControl:
    """Grant QUIC receive credit from what the application has consumed.

    aioquic raises a limit on its own once less than half of its *window* is
    left; a window of zero never satisfies that, so every raise comes from
    :meth:`update`, and aioquic only sends the frames announcing it.
    """

    def __init__(self, quic: QuicConnection) -> None:
        self._quic = quic
        quic._local_max_data_window = 0

    def update(self, streams: Mapping[int, QuicStream]) -> None:
        """Raise the stream and connection limits; call before transmitting."""
        quic = self._quic
        unread = 0
        for stream_id, stream in quic._streams.items():
            stream.max_stream_data_local_window = 0
            app = streams.get(stream_id)
            if app is None:
                continue
            unread += app.unread
            if app.closed or stream.receiver.final_size is not None:
                continue
            limit = stream.receiver.starting_offset() - app.unread + app.window
            # Batched: one MAX_STREAM_DATA per quarter window, not per read.
            if limit - stream.max_stream_data_local >= app.window // 4:
                stream.max_stream_data_local = limit
                quic._queue_stream(stream)
        limit = quic._local_max_data_consumed - unread + MAX_DATA_BYTES
        if limit - quic._local_max_data.value >= MAX_DATA_BYTES // 4:
            quic._local_max_data.value = limit


class QuicStream:
    """One bidirectional stream, as both the ``ByteReader`` and ``ByteWriter``."""

    def __init__(
        self,
        quic: QuicConnection,
        stream_id: int,
        *,
        wake: Callable[[], None],
        progress: Callable[[], Any],
    ) -> None:
        self.stream_id = stream_id
        #: Receive window; the relay widens it once the stream is a byte pipe.
        self.window = MAX_STREAM_DATA_BYTES
        #: True once :meth:`close` ran: nothing more is read or written.
        self.closed = False
        self._quic = quic
        self._wake = wake
        self._progress = progress
        self._buffer = bytearray()
        self._readable = asyncio.Event()
        self._eof = False
        self._read_error: ConnectionError | None = None
        self._write_error: ConnectionError | None = None
        if stream_is_unidirectional(stream_id):
            # The peer's own one-way stream: it has no sending part to end.
            self._write_error = ConnectionError("stream is read-only")

    @property
    def finished(self) -> bool:
        """Closed here, and both directions done for QUIC: no event can follow."""
        return self.closed and self.stream_id not in self._quic._streams

    @property
    def unread(self) -> int:
        """Received bytes the application has not read yet."""
        return len(self._buffer)

    # -- events from the connection ----------------------------------------

    def data_received(self, data: bytes, end_stream: bool) -> None:
        if end_stream:
            self._eof = True
        if not self.closed:
            self._buffer += data
            self._readable.set()

    def reset_received(self) -> None:
        self._eof = True
        self._read_error = ConnectionResetError("stream reset by peer")
        self._readable.set()

    def stop_received(self) -> None:
        self._write_error = ConnectionResetError("stream stopped by peer")

    def connection_lost(self) -> None:
        self._eof = True
        self._read_error = self._write_error = ConnectionError("connection closed")
        self._readable.set()

    # -- reader ------------------------------------------------------------

    async def read(self, size: int = -1) -> bytes:
        """Up to ``size`` buffered bytes (``-1``: all of them); ``b""`` at EOF."""
        while not (self._buffer or self._eof or self.closed):
            self._readable.clear()
            await self._readable.wait()
        if not self._buffer and self._read_error is not None:
            raise self._read_error
        count = len(self._buffer) if size < 0 else size
        data = bytes(self._buffer[:count])
        del self._buffer[:count]
        if data:
            self._wake()  # the credit this read frees has to reach the peer
        return data

    # -- writer ------------------------------------------------------------

    def write(self, data: bytes) -> None:
        if self.closed or self._write_error is not None:
            return  # drain() reports why
        self._quic.send_stream_data(self.stream_id, bytes(data))
        self._wake()

    async def drain(self) -> None:
        while True:
            if self._write_error is not None:
                raise self._write_error
            if unacknowledged_bytes(self._quic, self.stream_id) <= MAX_SEND_BUFFER_BYTES:
                return
            if self.closed:
                raise ConnectionError("stream closed")
            await self._progress()

    def is_closing(self) -> bool:
        return self.closed

    def close(self) -> None:
        """End both directions: FIN what was written, STOP_SENDING the peer.

        A peer that does not take the written bytes within
        ``STREAM_LINGER_TIMEOUT`` gets the sending part reset, so they are
        not kept for as long as it keeps the connection alive.
        """
        if self.closed:
            return
        self.closed = True
        self._buffer.clear()
        self._readable.set()
        if self._write_error is None:
            self._quic.send_stream_data(self.stream_id, b"", end_stream=True)
            asyncio.get_running_loop().call_later(STREAM_LINGER_TIMEOUT, self._reset)
        if not self._eof:
            self._quic.stop_stream(self.stream_id, 0)
        self._wake()

    def _reset(self) -> None:
        # No effect once every byte is acknowledged.
        self._quic.reset_stream(self.stream_id, 0)
        self._wake()
