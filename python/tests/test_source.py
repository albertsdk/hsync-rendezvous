"""Per-source accounting key and the read deadlines of the request phase."""

from __future__ import annotations

import asyncio
import json
import time

import pytest

from hsync_rendezvous.core.handler import RendezvousHandler
from hsync_rendezvous.core.source import source_key
from hsync_rendezvous.protocol.framing import read_ndjson
from hsync_rendezvous.transport.session import serve_rdv_session

CID = "A1b2C3d4E5f6G7h8I9j0K"
FP = "AA:BB:CC:DD:EE:FF:00:11:22:33:44:55:66:77:88:99:AA:BB:CC:DD:EE:FF:00:11:22:33:44:55:66:77:88:99"
PEER = "2001:db8:1:2::10"


@pytest.mark.parametrize(
    ("ip", "key"),
    [
        ("203.0.113.7", "203.0.113.7"),
        ("2001:db8:1:2::10", "2001:db8:1:2::/64"),
        ("2001:db8:1:2:ffff:ffff:ffff:ffff", "2001:db8:1:2::/64"),
        ("::ffff:203.0.113.7", "203.0.113.7"),
        ("fe80::1%eth0", "fe80::/64"),
        ("not-an-ip", "not-an-ip"),
    ],
)
def test_source_key_is_the_ipv4_address_or_the_ipv6_slash_64(ip: str, key: str) -> None:
    assert source_key(ip) == key


def test_distinct_ipv6_networks_keep_distinct_keys() -> None:
    assert source_key("2001:db8:1:2::1") != source_key("2001:db8:1:3::1")


class _Writer:
    def __init__(self) -> None:
        self.lines: list[bytes] = []
        self.closed = False

    def write(self, data: bytes) -> None:
        self.lines.append(data)

    async def drain(self) -> None:
        return None

    def close(self) -> None:
        self.closed = True

    def is_closing(self) -> bool:
        return self.closed


async def test_a_trickled_frame_is_abandoned_at_the_frame_deadline() -> None:
    """Regression: the idle timer restarted on every byte, so a trickle never ended."""
    reader = asyncio.StreamReader()

    async def trickle() -> None:
        for _ in range(100):
            reader.feed_data(b"x")
            await asyncio.sleep(0.02)

    feeder = asyncio.create_task(trickle())
    started = time.monotonic()
    try:
        frame = await read_ndjson(
            reader, bytearray(), max_bytes=8192, idle_timeout=1.0, frame_timeout=0.2
        )
    finally:
        feeder.cancel()
    assert frame is None
    assert time.monotonic() - started < 1.0


async def test_a_prompt_frame_is_unaffected_by_the_frame_deadline() -> None:
    reader = asyncio.StreamReader()
    reader.feed_data(b'{"a": 1}\n')
    frame = await read_ndjson(reader, bytearray(), max_bytes=8192, frame_timeout=0.2)
    assert frame == b'{"a": 1}'


def _register() -> bytes:
    frame = {
        "protocol_version": "rdv/1",
        "type": "register",
        "cid": CID,
        "bucket": "shared",
        "cert_fp": FP,
        "version": "1.0.0",
        "endpoints": [{"proto": "tcp", "host": "198.51.100.1", "port": 9443}],
    }
    return json.dumps(frame).encode() + b"\n"


async def test_a_session_that_never_ends_is_closed_at_the_session_deadline() -> None:
    """Regression: a peer pacing valid frames under the idle timer held its session forever."""
    handler = RendezvousHandler(enforce_rate_limits=False)
    reader = asyncio.StreamReader()

    async def pace() -> None:
        while True:
            reader.feed_data(_register())
            await asyncio.sleep(0.05)

    feeder = asyncio.create_task(pace())
    try:
        await asyncio.wait_for(
            serve_rdv_session(
                handler=handler,
                reader=reader,
                writer=_Writer(),
                peer_ip=PEER,
                peer_port=40000,
                proto="tcp",
                idle_timeout=1.0,
                session_timeout=0.3,
            ),
            timeout=2.0,
        )
    finally:
        feeder.cancel()
    assert handler.stats.drops["session_timeout"] == 1


async def test_a_relay_hand_off_outlives_the_session_deadline() -> None:
    """The deadline covers the NDJSON phase only: a relay listener stays open."""
    handler = RendezvousHandler(enforce_rate_limits=False)
    reader = asyncio.StreamReader()
    writer = _Writer()
    reader.feed_data(_register())
    listen = {"protocol_version": "rdv/1", "type": "relay_listen", "cid": CID, "bucket": "shared"}
    reader.feed_data(json.dumps(listen).encode() + b"\n")
    session = asyncio.create_task(
        serve_rdv_session(
            handler=handler,
            reader=reader,
            writer=writer,
            peer_ip=PEER,
            peer_port=40000,
            proto="tcp",
            session_timeout=0.2,
        )
    )
    try:
        await asyncio.sleep(0.5)
        assert not session.done()
        assert handler.relay.has_listener(CID, "shared")
        assert handler.stats.drops["session_timeout"] == 0
    finally:
        session.cancel()
        await asyncio.gather(session, return_exceptions=True)
