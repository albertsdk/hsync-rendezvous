# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""STUN responder on the QUIC/UDP listener (unit + real loopback).

The unit tests pin the RFC 5389 wire shape the client parses; the loopback tests
prove the contract on one real socket: a binding request sent to the QUIC port is
answered with the sender's own endpoint, a non-STUN datagram is not answered, and
the same port still serves a real ``rdv/1`` exchange.
"""

from __future__ import annotations

import asyncio
import json
import socket
import ssl
import struct

import pytest
from aioquic.asyncio import connect
from aioquic.quic.configuration import QuicConfiguration
from hsync_common.stun import STUN_HEADER_BYTES

from hsync_rendezvous.core.handler import RendezvousHandler
from hsync_rendezvous.server import RDV_ALPN, start_server
from hsync_rendezvous.transport.stun import (
    StunResponder,
    build_binding_response,
    is_binding_request,
)

COOKIE = b"\x21\x12\xa4\x42"
TXID = bytes(range(12))
CID = "A1b2C3d4E5f6G7h8I9j0K"
FP = "AA:BB:CC:DD:EE:FF:00:11:22:33:44:55:66:77:88:99:AA:BB:CC:DD:EE:FF:00:11:22:33:44:55:66:77:88:99"


def _binding_request(*, txid: bytes = TXID) -> bytes:
    return struct.pack("!HH", 0x0001, 0) + COOKIE + txid


def _xor_mapped_address(response: bytes) -> tuple[int, int, bytes]:
    """Parse the single XOR-MAPPED-ADDRESS of a success response."""
    assert response[0:2] == b"\x01\x01", "not a binding success"
    assert response[4:8] == COOKIE
    assert len(response) == STUN_HEADER_BYTES + int.from_bytes(response[2:4], "big")
    attr_type, length = struct.unpack("!HH", response[20:24])
    assert attr_type == 0x0020
    value = response[24 : 24 + length]
    reserved, family = value[0], value[1]
    assert reserved == 0
    port = struct.unpack("!H", value[2:4])[0] ^ 0x2112
    return family, port, value[4:]


class TestBindingRequest:
    def test_a_minimal_binding_request_is_recognized(self):
        assert is_binding_request(_binding_request()) is True

    def test_a_request_with_attributes_is_recognized(self):
        """The node never reads the attributes, but their length must add up."""
        software = struct.pack("!HH", 0x8022, 4) + b"hsyn"
        request = struct.pack("!HH", 0x0001, len(software)) + COOKIE + TXID + software
        assert is_binding_request(request) is True

    @pytest.mark.parametrize(
        "data",
        [
            b"",
            b"\x00\x01" + b"\x00" * 10,  # shorter than the header
            struct.pack("!HH", 0x0002, 0) + COOKIE + TXID,  # not a binding request
            struct.pack("!HH", 0x0001, 0) + b"\xde\xad\xbe\xef" + TXID,  # bad cookie
            _binding_request() + b"\x00",  # trailing byte
        ],
    )
    def test_malformed_datagrams_are_not_binding_requests(self, data):
        assert is_binding_request(data) is False

    def test_an_attribute_length_not_multiple_of_four_is_rejected(self):
        request = struct.pack("!HH", 0x0001, 2) + COOKIE + TXID + b"\x00\x00"
        assert is_binding_request(request) is False


class TestBindingResponse:
    def test_ipv4_answer_xors_port_and_address(self):
        response = build_binding_response(_binding_request(), "203.0.113.7", 51820)
        assert response is not None
        assert len(response) == 32
        assert response[8:20] == TXID, "the transaction id is echoed verbatim"
        family, port, x_address = _xor_mapped_address(response)
        assert family == 1
        assert port == 51820
        assert x_address == (int.from_bytes(bytes([203, 0, 113, 7]), "big") ^ 0x2112A442).to_bytes(
            4, "big"
        )

    def test_ipv6_answer_xors_against_cookie_and_transaction_id(self):
        response = build_binding_response(_binding_request(), "2001:db8::1", 51820)
        assert response is not None
        assert len(response) == 44
        family, port, x_address = _xor_mapped_address(response)
        assert family == 2
        assert port == 51820
        expected = bytes(
            byte ^ mask
            for byte, mask in zip(
                socket.inet_pton(socket.AF_INET6, "2001:db8::1"), COOKIE + TXID, strict=True
            )
        )
        assert x_address == expected

    def test_an_ipv4_mapped_source_is_answered_as_ipv4(self):
        """A dual-stack socket reports ``::ffff:a.b.c.d``; the peer dials IPv4."""
        response = build_binding_response(_binding_request(), "::ffff:198.51.100.9", 40000)
        assert response is not None
        family, _port, _x_address = _xor_mapped_address(response)
        assert family == 1

    def test_a_scoped_link_local_source_is_accepted(self):
        response = build_binding_response(_binding_request(), "fe80::1%eth0", 40000)
        assert response is not None
        family, _port, _x_address = _xor_mapped_address(response)
        assert family == 2

    @pytest.mark.parametrize("host", ["", "not-an-ip", "1.2.3.4.5"])
    def test_an_unusable_source_is_not_answered(self, host):
        assert build_binding_response(_binding_request(), host, 40000) is None

    def test_a_non_stun_datagram_is_not_answered(self):
        assert build_binding_response(b"\xc0" + b"\x00" * 30, "203.0.113.7", 40000) is None


class _Transport:
    """Minimal datagram-transport stand-in recording what the node sends."""

    def __init__(self, sent: list[tuple[bytes, object]]) -> None:
        self._sent = sent

    def sendto(self, data: bytes, addr: object) -> None:
        self._sent.append((data, addr))


class TestStunResponder:
    def test_a_binding_request_is_answered_and_consumes_the_datagram(self):
        sent: list[tuple[bytes, object]] = []
        responder = StunResponder()

        handled = responder.handle(_binding_request(), ("203.0.113.7", 51820), _Transport(sent))

        assert handled is True
        assert len(sent) == 1
        assert responder.answered == 1
        assert responder.dropped == 0

    def test_a_non_stun_datagram_is_handed_to_quic(self):
        sent: list[tuple[bytes, object]] = []
        responder = StunResponder()

        handled = responder.handle(b"\x40" + b"\x00" * 40, ("203.0.113.7", 51820), _Transport(sent))

        assert handled is False
        assert sent == []
        assert responder.answered == 0

    def test_the_per_source_budget_drops_further_requests_silently(self):
        """The amplification ceiling: over budget means no answer, not a reply."""
        sent: list[tuple[bytes, object]] = []
        responder = StunResponder(rate=0.001, burst=2, max_sources=8)

        outcomes = [
            responder.handle(_binding_request(), ("203.0.113.7", 51820), _Transport(sent))
            for _ in range(4)
        ]

        # Every request was STUN (so never reaches aioquic) but only two answered.
        assert outcomes == [True, True, True, True]
        assert len(sent) == 2
        assert responder.answered == 2
        assert responder.dropped == 2

    def test_the_budget_is_per_source(self):
        sent: list[tuple[bytes, object]] = []
        responder = StunResponder(rate=0.001, burst=1, max_sources=8)

        responder.handle(_binding_request(), ("203.0.113.7", 51820), _Transport(sent))
        responder.handle(_binding_request(), ("198.51.100.9", 51820), _Transport(sent))

        assert len(sent) == 2

    def test_an_ipv6_slash_64_is_one_source(self):
        """Regression: rotating addresses inside a /64 multiplied the amplification budget."""
        sent: list[tuple[bytes, object]] = []
        responder = StunResponder(rate=0.001, burst=1, max_sources=8)

        responder.handle(_binding_request(), ("2001:db8:7::1", 51820), _Transport(sent))
        responder.handle(_binding_request(), ("2001:db8:7::2", 51820), _Transport(sent))
        responder.handle(_binding_request(), ("2001:db8:8::1", 51820), _Transport(sent))

        assert len(sent) == 2
        assert responder.dropped == 1

    def test_an_oversized_request_is_rejected(self):
        """A bound on the declared length keeps junk from being answered."""
        request = struct.pack("!HH", 0x0001, 100) + COOKIE + TXID + b"\x00" * 100
        assert is_binding_request(request) is False

    def test_a_quic_datagram_is_not_a_binding_request(self):
        """A QUIC long header starts with 0x80|c1x, never 0x0001."""
        assert is_binding_request(b"\xc0\x00\x00\x00\x01" + b"\x00" * 20) is False


class _UdpAnswers(asyncio.DatagramProtocol):
    """Collects the datagrams a test client receives."""

    def __init__(self) -> None:
        self.received: asyncio.Queue[bytes] = asyncio.Queue()

    def datagram_received(self, data: bytes, addr: object) -> None:
        self.received.put_nowait(data)


async def _bind_client_socket() -> tuple[asyncio.DatagramTransport, _UdpAnswers, socket.socket]:
    loop = asyncio.get_running_loop()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setblocking(False)
    # asyncio takes a passed-in socket as already bound, so bind it explicitly:
    # the test reads its own port to verify the XOR-MAPPED-ADDRESS answer.
    sock.bind(("127.0.0.1", 0))
    protocol = _UdpAnswers()
    transport, _ = await loop.create_datagram_endpoint(lambda: protocol, sock=sock)
    return transport, protocol, sock


@pytest.mark.asyncio
async def test_loopback_stun_answer_and_quic_on_the_same_port() -> None:
    """One socket answers STUN and still serves a real ``rdv/1`` exchange."""
    handler = RendezvousHandler()
    server, port, _identity = await start_server("127.0.0.1", 0, handler, retry=True, stun=True)
    try:
        transport, protocol, sock = await _bind_client_socket()
        try:
            client_port = sock.getsockname()[1]
            transport.sendto(_binding_request(), ("127.0.0.1", port))
            answer = await asyncio.wait_for(protocol.received.get(), timeout=5.0)
        finally:
            transport.close()

        family, reported_port, _x_address = _xor_mapped_address(answer)
        assert family == 1
        assert reported_port == client_port, "the peer learns its own udp endpoint"

        # The same port still serves QUIC: a real register/ack round-trip.
        client_config = QuicConfiguration(
            is_client=True, alpn_protocols=[RDV_ALPN], verify_mode=ssl.CERT_NONE
        )
        frame = {
            "protocol_version": "rdv/1",
            "type": "register",
            "cid": CID,
            "bucket": "shared",
            "group": "home",
            "cert_fp": FP,
            "version": "1.0.0",
            "endpoints": [{"proto": "tcp", "host": "198.51.100.7", "port": 443}],
        }
        async with connect("127.0.0.1", port, configuration=client_config) as quic:
            reader, writer = await quic.create_stream()
            writer.write((json.dumps(frame) + "\n").encode("utf-8"))
            await writer.drain()
            response = json.loads(await asyncio.wait_for(reader.readline(), timeout=5.0))
            writer.close()
        assert response["type"] == "ack"
    finally:
        server.close()


@pytest.mark.asyncio
async def test_loopback_stun_disabled_leaves_the_datagram_unanswered() -> None:
    """``--no-stun``: the same binding request gets no reply."""
    handler = RendezvousHandler()
    server, port, _identity = await start_server("127.0.0.1", 0, handler, retry=True, stun=False)
    try:
        transport, protocol, _sock = await _bind_client_socket()
        try:
            transport.sendto(_binding_request(), ("127.0.0.1", port))
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(protocol.received.get(), timeout=0.5)
        finally:
            transport.close()
    finally:
        server.close()
