"""Memory and work bounds of the QUIC listener, over real loopback connections.

Every bound is observed on the server's own connection objects: how many bytes
it accepted (the connection's flow-control usage) and how many connections it
built. The client side is bent where a test needs a peer that misbehaves.
"""

from __future__ import annotations

import asyncio
import json
import ssl
from contextlib import asynccontextmanager, suppress

import pytest
from aioquic.asyncio import connect
from aioquic.buffer import Buffer
from aioquic.quic.configuration import QuicConfiguration
from aioquic.quic.connection import QuicConnection

from hsync_rendezvous.core.handler import RendezvousHandler
from hsync_rendezvous.server import RDV_ALPN, ConnectionGuard, start_server
from hsync_rendezvous.transport import quic_flow

LISTENER = "A1b2C3d4E5f6G7h8I9j0K"
DIALER = "Z9y8X7w6V5u4T3s2R1q0P"
FP = ":".join(["AA"] * 32)
FLOOD = 4 * 1024 * 1024


def _client_config(**windows: int) -> QuicConfiguration:
    return QuicConfiguration(
        is_client=True, alpn_protocols=[RDV_ALPN], verify_mode=ssl.CERT_NONE, **windows
    )


def _line(**frame: object) -> bytes:
    return (json.dumps({"protocol_version": "rdv/1", **frame}) + "\n").encode()


def _ignore_stop_sending(quic: QuicConnection) -> None:
    """Make a client keep sending on a stream the node stopped."""
    _handler, epochs = quic._QuicConnection__frame_handlers[0x05]

    def _discard(_context: object, _frame_type: int, buf: Buffer) -> None:
        buf.pull_uint_var()
        buf.pull_uint_var()

    quic._QuicConnection__frame_handlers[0x05] = (_discard, epochs)


def _received(server) -> int:
    """Stream bytes the node accepted, over every live connection."""
    return sum(p._quic._local_max_data.used for p in set(server._protocols.values()))


async def _settle(server) -> int:
    """The accepted byte count once it stops growing."""
    previous = -1
    while (current := _received(server)) != previous:
        previous = current
        await asyncio.sleep(0.3)
    return current


@asynccontextmanager
async def _node(**kwargs: object):
    guard = kwargs.pop("guard", None)
    handler = RendezvousHandler(relay_open_buckets=True, **kwargs)
    server, port, _ = await start_server("127.0.0.1", 0, handler, connection_guard=guard)
    try:
        yield server, port
    finally:
        server.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("peer_obeys_stop", [True, False])
async def test_nothing_is_buffered_for_a_dropped_stream(peer_obeys_stop: bool) -> None:
    async with _node() as (server, port):
        async with connect("127.0.0.1", port, configuration=_client_config()) as client:
            _reader, writer = await client.create_stream()
            stream_id = writer.get_extra_info("stream_id")
            if not peer_obeys_stop:
                _ignore_stop_sending(client._quic)
            writer.write(b"x" * 9000)
            await asyncio.sleep(0.3)
            before = _received(server)
            with suppress(RuntimeError, AssertionError):
                client._quic.send_stream_data(stream_id, b"x" * FLOOD)
                client.transmit()

            assert await _settle(server) - before <= 128 * 1024


@pytest.mark.asyncio
async def test_a_stream_over_the_session_cap_cannot_push_data() -> None:
    async with _node() as (server, port):
        async with connect("127.0.0.1", port, configuration=_client_config()) as client:
            held = []
            for _ in range(4):
                _reader, writer = await client.create_stream()
                writer.write(b"{")
                held.append(writer)
            _reader, refused = await client.create_stream()
            refused.write(b"x" * FLOOD)

            assert await _settle(server) <= 256 * 1024


@asynccontextmanager
async def _relay_session(port: int, listener_config: QuicConfiguration):
    """A paired relay: yields ``(dialer, acceptor)`` stream pairs."""
    async with connect("127.0.0.1", port, configuration=listener_config) as listener:
        reader, writer = await listener.create_stream()
        writer.write(
            _line(
                type="register",
                cid=LISTENER,
                bucket="shared",
                cert_fp=FP,
                version="1.0.0",
                capacity=20,
                connected=0,
                endpoints=[{"proto": "tcp", "host": "198.51.100.7", "port": 4000}],
            )
        )
        await reader.readline()
        control_reader, control_writer = await listener.create_stream()
        control_writer.write(_line(type="relay_listen", cid=LISTENER, bucket="shared"))
        await control_reader.readline()
        async with connect("127.0.0.1", port, configuration=_client_config()) as requester:
            dialer = await requester.create_stream()
            dialer[1].write(
                _line(type="relay_connect", cid=DIALER, bucket="shared", target_cid=LISTENER)
            )
            relay_id = json.loads(await control_reader.readline())["relay_id"]
            assert json.loads(await dialer[0].readline())["type"] == "relay_ok"
            acceptor = await listener.create_stream()
            acceptor[1].write(
                _line(type="relay_attach", cid=LISTENER, bucket="shared", relay_id=relay_id)
            )
            await asyncio.sleep(0.1)
            yield dialer, acceptor


@pytest.mark.asyncio
async def test_a_slow_relay_receiver_holds_the_sender_back() -> None:
    async with _node() as (server, port):
        config = _client_config(max_data=65536, max_stream_data=65536)
        async with _relay_session(port, config) as (dialer, acceptor):
            listener = acceptor[1].transport._protocol._quic
            listener._write_connection_limits = lambda *a, **kw: None
            listener._write_stream_limits = lambda *a, **kw: None

            dialer[1].write(b"x" * FLOOD)

            assert await _settle(server) <= 512 * 1024


@pytest.mark.asyncio
async def test_a_relay_delivers_a_transfer_larger_than_every_window() -> None:
    async with _node() as (_server, port):
        async with _relay_session(port, _client_config()) as (dialer, acceptor):
            payload = bytes(range(256)) * (FLOOD // 256)
            dialer[1].write(payload)
            dialer[1].write_eof()

            assert await asyncio.wait_for(acceptor[0].readexactly(FLOOD), 30) == payload


@pytest.mark.asyncio
async def test_a_refused_connection_builds_no_quic_state() -> None:
    guard = ConnectionGuard(handshake_rate=10_000.0, handshake_burst=10_000, active_max=1)
    async with _node(guard=guard) as (server, port):
        built = []
        create = server._create_protocol

        def _counting(*args: object, **kwargs: object):
            built.append(1)
            return create(*args, **kwargs)

        server._create_protocol = _counting
        async with connect("127.0.0.1", port, configuration=_client_config()):
            with pytest.raises((ConnectionError, TimeoutError)):
                async with asyncio.timeout(1.5):
                    async with connect("127.0.0.1", port, configuration=_client_config()):
                        pass

            assert len(built) == 1
            assert guard.open_count("127.0.0.1") == 1


@pytest.mark.asyncio
async def test_a_closed_stream_is_reset_when_its_bytes_are_not_taken(monkeypatch) -> None:
    calls: list[str] = []

    class _Quic:
        def send_stream_data(self, *_args: object, **_kwargs: object) -> None:
            calls.append("fin")

        def stop_stream(self, *_args: object) -> None:
            calls.append("stop")

        def reset_stream(self, *_args: object) -> None:
            calls.append("reset")

    monkeypatch.setattr(quic_flow, "STREAM_LINGER_TIMEOUT", 0.01)
    stream = quic_flow.QuicStream(_Quic(), 0, wake=lambda: None, progress=asyncio.sleep)
    stream.close()
    stream.close()
    assert calls == ["fin", "stop"]
    await asyncio.sleep(0.05)
    assert calls == ["fin", "stop", "reset"]


def test_the_private_aioquic_fields_the_flow_control_uses_exist() -> None:
    quic = QuicConnection(
        configuration=QuicConfiguration(is_client=True, alpn_protocols=[RDV_ALPN])
    )
    stream_id = quic.get_next_available_stream_id()
    quic.send_stream_data(stream_id, b"abc")
    stream = quic._streams[stream_id]
    assert quic_flow.unacknowledged_bytes(quic, stream_id) == 3
    assert quic._local_max_data.value == quic.configuration.max_data
    assert quic._local_max_data_consumed == 0
    assert quic._local_max_data_window > 0
    assert stream.max_stream_data_local > 0
    assert stream.max_stream_data_local_window > 0
    assert stream.receiver.starting_offset() == 0
    assert stream.receiver.final_size is None
    assert callable(quic._queue_stream)


@pytest.mark.asyncio
async def test_finished_streams_leave_nothing_behind(monkeypatch) -> None:
    """A long-lived connection opens one stream per exchange."""
    monkeypatch.setattr(quic_flow, "STREAM_LINGER_TIMEOUT", 0.2)
    failures: list[dict[str, object]] = []
    asyncio.get_running_loop().set_exception_handler(lambda _loop, ctx: failures.append(ctx))
    async with _node() as (server, port):
        async with connect("127.0.0.1", port, configuration=_client_config()) as client:

            async def exchange() -> None:
                reader, writer = await client.create_stream()
                writer.write(_line(type="query", bucket="shared"))
                writer.write_eof()
                await reader.read()

            for _ in range(20):
                await exchange()
            await asyncio.sleep(0.5)  # past the linger timer of every stream
            await exchange()  # a new stream drops the finished ones

            (protocol,) = set(server._protocols.values())
            assert len(protocol._streams) == 1
    assert failures == []


@pytest.mark.asyncio
async def test_a_unidirectional_stream_is_stopped_and_the_connection_survives() -> None:
    failures: list[dict[str, object]] = []
    asyncio.get_running_loop().set_exception_handler(lambda _loop, ctx: failures.append(ctx))
    async with _node() as (server, port):
        async with connect("127.0.0.1", port, configuration=_client_config()) as client:
            _reader, stray = await client.create_stream(is_unidirectional=True)
            stray.write(b"x" * FLOOD)
            assert await _settle(server) <= 256 * 1024

            reader, writer = await client.create_stream()
            writer.write(_line(type="ping"))
            writer.write_eof()
            await asyncio.wait_for(reader.read(), 5)
    assert failures == []
