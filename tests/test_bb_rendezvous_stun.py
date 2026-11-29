"""Black-box STUN endpoint-discovery tests (RFC 5389 binding on the QUIC/UDP port).

The node answers binding requests on the same socket that serves QUIC, so the
suite speaks raw datagrams and decodes only the wire answer: nothing here imports
``hsync_rendezvous``, and the same tests must pass against any other port of the
``rdv/1`` contract.
"""

from __future__ import annotations

import random
import socket
import struct

import pytest
from harness import RdvClient, query_frame, random_cid, register_frame

_MAGIC_COOKIE = 0x2112A442
_BINDING_REQUEST = 0x0001
_BINDING_RESPONSE = 0x0101
_ATTR_XOR_MAPPED_ADDRESS = 0x0020
_FAMILY_IPV4 = 0x01
_FAMILY_IPV6 = 0x02
_HEADER = struct.Struct("!HHI12s")
_ATTRIBUTE = struct.Struct("!HH")


def _binding_request(txid: bytes) -> bytes:
    """A bare 20-byte binding request: type, zero attributes, magic cookie, txid."""
    return _HEADER.pack(_BINDING_REQUEST, 0, _MAGIC_COOKIE, txid)


def _xor_mapped_address(answer: bytes, txid: bytes) -> tuple[int, int, bytes]:
    """Decode the XOR-MAPPED-ADDRESS of *answer*, asserting the response header.

    Returns ``(family, port, address_bytes)`` with the XOR undone, so the caller
    compares it against the endpoint it actually sent from.
    """
    msg_type, length, cookie, echoed = _HEADER.unpack_from(answer)
    assert msg_type == _BINDING_RESPONSE, f"unexpected message type {msg_type:#06x}"
    assert cookie == _MAGIC_COOKIE
    assert echoed == txid, "the answer must echo the request transaction id"
    assert length == len(answer) - _HEADER.size, "declared length must match the datagram"

    offset = _HEADER.size
    while offset < len(answer):
        attr_type, attr_len = _ATTRIBUTE.unpack_from(answer, offset)
        value = answer[offset + _ATTRIBUTE.size : offset + _ATTRIBUTE.size + attr_len]
        if attr_type == _ATTR_XOR_MAPPED_ADDRESS:
            family = value[1]
            port = struct.unpack("!H", value[2:4])[0]
            # IPv4 XORs against the magic cookie only; IPv6 against cookie + txid.
            key = struct.pack("!I", _MAGIC_COOKIE)
            if family == _FAMILY_IPV6:
                key += txid
            port ^= (key[0] << 8) | key[1]
            return family, port, bytes(a ^ b for a, b in zip(value[4:], key, strict=True))
        offset += _ATTRIBUTE.size + attr_len + (-attr_len % 4)
    raise AssertionError("the answer carries no XOR-MAPPED-ADDRESS attribute")


def _txid(rng: random.Random) -> bytes:
    """A per-test transaction id drawn from the seeded RNG (reproducible failures)."""
    return rng.getrandbits(96).to_bytes(12, "big")


def test_binding_request_reports_the_senders_own_endpoint(rendezvous_factory, rng) -> None:
    # Given: a node with the STUN responder enabled (the default)
    handle = rendezvous_factory()
    txid = _txid(rng)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(2.0)
        sock.bind(("127.0.0.1", 0))
        local_port = sock.getsockname()[1]

        # When: an unauthenticated binding request hits the QUIC/UDP socket
        sock.sendto(_binding_request(txid), ("127.0.0.1", handle.port))
        answer, _ = sock.recvfrom(2048)

    # Then: the reflexive address is the requester's own endpoint
    family, port, address = _xor_mapped_address(answer, txid)
    assert family == _FAMILY_IPV4
    assert port == local_port
    assert socket.inet_ntoa(address) == "127.0.0.1"


def test_ipv6_listener_answers_with_an_ipv6_mapping(rendezvous_factory, rng) -> None:
    # Given: a node bound to the IPv6 loopback
    handle = rendezvous_factory(host="[::1]")
    txid = _txid(rng)
    with socket.socket(socket.AF_INET6, socket.SOCK_DGRAM) as sock:
        sock.settimeout(2.0)
        sock.bind(("::1", 0))
        local_port = sock.getsockname()[1]

        # When: a binding request is sent over IPv6
        sock.sendto(_binding_request(txid), ("::1", handle.port))
        answer, _ = sock.recvfrom(2048)

    # Then: the answer uses the IPv6 family and the IPv6 XOR key (cookie + txid)
    family, port, address = _xor_mapped_address(answer, txid)
    assert family == _FAMILY_IPV6
    assert port == local_port
    assert address == socket.inet_pton(socket.AF_INET6, "::1")


def test_no_stun_flag_silences_the_responder(rendezvous_factory, rng) -> None:
    # Given: a node started with --no-stun
    handle = rendezvous_factory(args=("--no-stun",))
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(1.0)

        # When: a valid binding request is sent
        sock.sendto(_binding_request(_txid(rng)), ("127.0.0.1", handle.port))

        # Then: it is dropped unparsed, exactly like any other UDP garbage
        with pytest.raises(TimeoutError):
            sock.recvfrom(2048)


@pytest.mark.asyncio
async def test_malformed_request_is_dropped_and_quic_keeps_serving(
    rendezvous_factory, bucket, rng
) -> None:
    # Given: a datagram that looks like a binding request but carries a bad cookie
    handle = rendezvous_factory()
    bogus = _HEADER.pack(_BINDING_REQUEST, 0, 0xDEADBEEF, _txid(rng))
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(1.0)

        # When: it reaches the shared socket
        sock.sendto(bogus, ("127.0.0.1", handle.port))

        # Then: it gets no answer (the demux never treats it as STUN)
        with pytest.raises(TimeoutError):
            sock.recvfrom(2048)

    # And: QUIC on that same socket still serves a complete exchange
    cid = random_cid(rng)
    async with RdvClient(handle.port) as client:
        ack = await client.exchange(register_frame(cid, bucket))
        response = await client.exchange(query_frame(bucket))
    assert ack["type"] == "ack"
    assert response["count"] == 1
    assert response["peers"][0]["cid"] == cid
