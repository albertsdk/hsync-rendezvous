"""QUIC/UDP transport for ``rdv/1`` (aioquic).

A thin adapter around aioquic: the single QUIC/UDP listener, the mandatory
RETRY + address-validation tokens (``retry`` aioquic flag), per-connection peer
tracking (STUN-echo source) and the NDJSON-over-bidi-stream framing via the
shared :mod:`hsync_rendezvous.transport.session` loop. All business rules live in
``hsync_rendezvous.core.handler.RendezvousHandler`` and are fully testable without
sockets.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable

from aioquic.asyncio.protocol import QuicConnectionProtocol
from aioquic.asyncio.server import QuicServer
from aioquic.buffer import Buffer
from aioquic.quic.configuration import SMALLEST_MAX_DATAGRAM_SIZE, QuicConfiguration
from aioquic.quic.connection import QuicConnection
from aioquic.quic.events import (
    ConnectionTerminated,
    QuicEvent,
    StopSendingReceived,
    StreamDataReceived,
    StreamReset,
)
from aioquic.quic.packet import QuicPacketType, pull_quic_header
from hsync_common.protocol.rendezvous import RDV_ALPN, RDV_IDLE_TIMEOUT

from hsync_rendezvous.core.diagnostics import debug_event
from hsync_rendezvous.core.guard import ConnectionGuard
from hsync_rendezvous.core.handler import RendezvousHandler
from hsync_rendezvous.core.identity import NodeIdentity
from hsync_rendezvous.core.limits import (
    MAX_DATA_BYTES,
    MAX_RELAY_STREAM_DATA_BYTES,
    MAX_RELAY_STREAMS_PER_CONNECTION,
    MAX_SESSIONS_PER_CONNECTION,
    MAX_STREAM_DATA_BYTES,
)
from hsync_rendezvous.protocol.streams import Address
from hsync_rendezvous.transport.quic_flow import QuicFlowControl, QuicStream
from hsync_rendezvous.transport.session import serve_rdv_session
from hsync_rendezvous.transport.stun import StunResponder

__all__ = [
    "RendezvousQuicProtocol",
    "RendezvousQuicServer",
    "build_quic_configuration",
    "protocol_factory",
    "serve_quic_port",
]


def build_quic_configuration(
    identity: NodeIdentity, *, idle_timeout: float = RDV_IDLE_TIMEOUT
) -> QuicConfiguration:
    """Server-side QUIC/TLS configuration bound to the given TLS identity."""
    config = QuicConfiguration(
        is_client=False,
        alpn_protocols=[RDV_ALPN],
        idle_timeout=idle_timeout,
        max_stream_data=MAX_STREAM_DATA_BYTES,
        max_data=MAX_DATA_BYTES,
    )
    config.certificate = identity.certificate
    config.private_key = identity.private_key
    return config


class RendezvousQuicProtocol(QuicConnectionProtocol):
    """One QUIC/UDP connection; every bidirectional stream is a ``rdv/1`` session.

    ``boot_handler`` is bound by the orchestrator (``server.start_server``)
    before the first datagram is dispatched (class attribute shared by all
    connections of the server). The connection exists only once
    :class:`RendezvousQuicServer` admitted it; ``guard`` releases that
    admission when it ends.
    """

    boot_handler: RendezvousHandler

    def __init__(self, quic: QuicConnection, guard: ConnectionGuard | None = None) -> None:
        super().__init__(quic)
        self.guard = guard
        # True while this connection is counted on the guard: one release per
        # admission, even if QUIC surfaces ConnectionTerminated twice.
        self.admitted_on_guard = False
        self.peer_addr: tuple[str, int] | None = None
        self._flow = QuicFlowControl(quic)
        self._streams: dict[int, QuicStream] = {}
        # Set, then replaced, after every transmit: what a paused writer waits on.
        self._progressed = asyncio.Event()
        # Relay streams currently bridged on this connection. Tracked separately
        # from the rendezvous sessions so the relay headroom never raises the
        # per-connection budget a plain ``rdv/1`` client may pin.
        self._relay_streams = 0
        # Strong references to the per-session tasks, which the loop alone
        # would let be garbage-collected while running.
        self._stream_tasks: set[asyncio.Task[None]] = set()

    def datagram_received(self, data: bytes | str, addr: Address) -> None:
        if self.peer_addr is None:
            # The observed source endpoint: both the anti-amplification ground
            # truth and the STUN-echo answer (observed NAT-mapped port).
            self.peer_addr = (str(addr[0]), int(addr[1]))
        super().datagram_received(data, addr)

    def transmit(self) -> None:
        self._flow.update(self._streams)
        super().transmit()
        self._progressed.set()
        self._progressed = asyncio.Event()

    def quic_event_received(self, event: QuicEvent) -> None:
        if isinstance(event, ConnectionTerminated):
            # The guard's active count must converge to the real population.
            if self.admitted_on_guard and self.guard is not None:
                self.admitted_on_guard = False
                self.guard.release(self._observed_peer()[0], transport="quic")
            for stream in self._streams.values():
                stream.connection_lost()
            self._streams.clear()
        elif isinstance(event, (StreamDataReceived, StreamReset, StopSendingReceived)):
            existing = self._streams.get(event.stream_id)
            stream = existing or QuicStream(
                self._quic,
                event.stream_id,
                wake=self._transmit_soon,
                progress=self._wait_progress,
            )
            if existing is None:
                # A connection lives for days and opens a stream per exchange.
                self._streams = {k: s for k, s in self._streams.items() if not s.finished}
                self._streams[event.stream_id] = stream
            if isinstance(event, StreamDataReceived):
                stream.data_received(event.data, event.end_stream)
            elif isinstance(event, StreamReset):
                stream.reset_received()
            else:
                stream.stop_received()
            if existing is None:
                self._spawn_stream(stream)

    async def _wait_progress(self) -> None:
        await self._progressed.wait()

    def _observed_peer(self) -> tuple[str, int]:
        """Observed source endpoint, or a placeholder before the first datagram."""
        return self.peer_addr if self.peer_addr is not None else ("0.0.0.0", 0)

    def _spawn_stream(self, stream: QuicStream) -> None:
        peer = self._observed_peer()
        rendezvous_streams = max(0, len(self._stream_tasks) - self._relay_streams)
        # rdv/1 uses client-initiated bidirectional streams only (id % 4 == 0),
        # one per exchange; the relay adds one long-lived stream per paired
        # session on its own budget. A stream of another kind, or past either
        # bound, is closed unread instead of pinning a session task.
        if (
            stream.stream_id % 4 != 0
            or rendezvous_streams >= MAX_SESSIONS_PER_CONNECTION
            or self._relay_streams >= MAX_RELAY_STREAMS_PER_CONNECTION
        ):
            debug_event("stream refused session-cap", peer=f"{peer[0]}:{peer[1]}")
            stream.close()
            return
        debug_event("session open", peer=f"{peer[0]}:{peer[1]}")
        task = asyncio.create_task(self._serve_stream(stream))
        self._stream_tasks.add(task)
        task.add_done_callback(self._stream_tasks.discard)

    async def _serve_stream(self, stream: QuicStream) -> None:
        peer_ip, peer_port = self._observed_peer()
        relay_stream = False

        def _on_relay_handoff() -> None:
            nonlocal relay_stream
            relay_stream = True
            self._relay_streams += 1
            stream.window = MAX_RELAY_STREAM_DATA_BYTES
            self._transmit_soon()

        try:
            await serve_rdv_session(
                handler=self.boot_handler,
                reader=stream,
                writer=stream,
                peer_ip=peer_ip,
                peer_port=peer_port,
                proto="udp",
                on_relay_handoff=_on_relay_handoff,
            )
        finally:
            debug_event("session close", peer=f"{peer_ip}:{peer_port}")
            if relay_stream:
                self._relay_streams = max(0, self._relay_streams - 1)
            stream.close()


def protocol_factory(
    handler: RendezvousHandler, guard: ConnectionGuard | None = None
) -> Callable[..., RendezvousQuicProtocol]:
    """Build the aioquic ``create_protocol`` callable for one shared handler.

    aioquic instantiates one protocol object per QUIC connection; the closure
    binds the process-wide :class:`RendezvousHandler` and the optional :class:`ConnectionGuard`
    to each instance.
    """

    def _create(quic: QuicConnection, stream_handler: object = None) -> RendezvousQuicProtocol:
        protocol = RendezvousQuicProtocol(quic, guard)
        protocol.boot_handler = handler
        return protocol

    return _create


class RendezvousQuicServer(QuicServer):
    """The QUIC/UDP listener: STUN responder and admission in front of aioquic.

    aioquic routes a datagram by its destination connection id and silently drops
    whatever it cannot parse, so the binding requests of the direct data plane
    have to be answered here: at this layer a datagram still belongs to no
    connection. It is also the only place that can refuse a source *before* a
    ``QuicConnection`` and its TLS handshake exist: an Initial that would open
    one is admitted against the ``ConnectionGuard`` first, and a refused one is
    dropped in silence. Everything else is handed to ``QuicServer`` unchanged,
    including the RETRY/version-negotiation paths.
    """

    def __init__(
        self,
        *,
        configuration: QuicConfiguration,
        create_protocol: Callable[..., QuicConnectionProtocol] | None = None,
        retry: bool = False,
        stun: StunResponder | None = None,
        guard: ConnectionGuard | None = None,
    ) -> None:
        super().__init__(
            configuration=configuration,
            create_protocol=create_protocol or QuicConnectionProtocol,
            retry=retry,
        )
        self.stun = stun
        self.guard = guard

    def datagram_received(self, data: bytes | str, addr: Address) -> None:
        stun = self.stun
        if (
            stun is not None
            and isinstance(data, bytes)
            and stun.handle(data, addr, self._transport)
        ):
            return
        guard = self.guard
        opening = (
            None if guard is None or not isinstance(data, bytes) else self._opening(data, addr)
        )
        if guard is None or opening is None:
            super().datagram_received(data, addr)
            return
        peer_ip = str(addr[0])
        if not guard.admit(peer_ip, transport="quic"):
            debug_event("connection refused ip-guard", peer=peer_ip)
            return
        super().datagram_received(data, addr)
        protocol = self._protocols.get(opening)
        if isinstance(protocol, RendezvousQuicProtocol):
            protocol.admitted_on_guard = True
        else:
            guard.release(peer_ip, transport="quic")

    def _opening(self, data: bytes, addr: Address) -> bytes | None:
        """Destination id of a datagram that would open a connection, else ``None``.

        Mirrors the conditions under which ``QuicServer`` builds one: an Initial
        of a supported version for an unknown id, carrying a valid address
        validation token when RETRY is on.
        """
        try:
            header = pull_quic_header(
                Buffer(data=data), host_cid_length=self._configuration.connection_id_length
            )
        except ValueError:
            return None
        if (
            header.destination_cid in self._protocols
            or len(data) < SMALLEST_MAX_DATAGRAM_SIZE
            or header.packet_type != QuicPacketType.INITIAL
            or header.version not in self._configuration.supported_versions
        ):
            return None
        if self._retry is not None:
            if not header.token:
                return None
            try:
                self._retry.validate_token(
                    address=addr,
                    destination_cid=header.destination_cid,
                    token=header.token,
                    now=self._loop.time(),
                )
            except ValueError:
                return None
        return bytes(header.destination_cid)


async def serve_quic_port(
    port: int,
    *,
    host: str,
    config: QuicConfiguration,
    retry: bool,
    factory: Callable[..., QuicConnectionProtocol],
    stun: StunResponder | None = None,
    guard: ConnectionGuard | None = None,
) -> tuple[RendezvousQuicServer, int]:
    """Bind one QUIC/UDP listener; returns ``(server, real_bound_port)``.

    Mirrors :func:`aioquic.asyncio.serve` but builds :class:`RendezvousQuicServer`,
    so the STUN responder sees every datagram before aioquic's connection-id
    demultiplexing drops it.
    """
    loop = asyncio.get_running_loop()
    _, server = await loop.create_datagram_endpoint(
        lambda: RendezvousQuicServer(
            configuration=config,
            create_protocol=factory,
            retry=retry,
            stun=stun,
            guard=guard,
        ),
        local_addr=(host, port),
    )
    transport = server._transport
    sockname = transport.get_extra_info("sockname") if transport is not None else None
    return server, int(sockname[1]) if sockname is not None else int(port)
