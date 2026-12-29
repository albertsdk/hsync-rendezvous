"""Who may relay, for how long, and how much of the node one source may hold."""

from __future__ import annotations

import asyncio
import json

import pytest
from hsync_common.protocol.rdv_tokens import derive_bucket_token
from pydantic import SecretStr
from test_relay import (
    CID,
    DIALER_IP,
    LISTENER_IP,
    Side,
    _attach,
    _connect,
    _open_listener,
    _registry,
)

from hsync_rendezvous.core.handler import RendezvousHandler
from hsync_rendezvous.core.relay import RelayHandoff, RelayQuotas
from hsync_rendezvous.core.resources import ResourceLimits

FINGERPRINT = "ab" * 32
CERT_FP = ":".join(["AA"] * 32)


def _frame(kind: str, **fields: object) -> str:
    return json.dumps({"protocol_version": "rdv/1", "type": kind, "bucket": "shared", **fields})


def _gated(**kwargs: object) -> tuple[RendezvousHandler, str]:
    handler = RendezvousHandler(
        protected_buckets=("shared",),
        group_keys={"shared": SecretStr("kshared")},
        node_fingerprint=FINGERPRINT,
        **kwargs,
    )
    return handler, derive_bucket_token(b"kshared", "shared", FINGERPRINT)


def _connect_frame(**extra: object) -> str:
    return _frame("relay_connect", cid=CID, target_cid=CID, **extra)


def _handle(handler: RendezvousHandler, raw: str, ip: str = DIALER_IP):
    return handler.handle(raw, peer_ip=ip, peer_port=1)


def test_an_open_bucket_is_not_relayed_by_default() -> None:
    handler = RendezvousHandler()

    reply = _handle(handler, _connect_frame())

    assert json.loads(reply)["error"] == "relay_unavailable"


def test_a_token_gated_bucket_is_relayed_by_default() -> None:
    handler, token = _gated()

    assert isinstance(_handle(handler, _connect_frame(bucket_token=token)), RelayHandoff)


def test_the_operator_can_open_the_relay_to_open_buckets() -> None:
    handler = RendezvousHandler(relay_open_buckets=True)

    assert isinstance(_handle(handler, _connect_frame()), RelayHandoff)


def test_a_session_is_capped_in_bytes_and_time_by_default() -> None:
    quotas = RendezvousHandler().relay.quotas

    assert 0 < quotas.session_bytes <= 4 * 1024**3
    assert 0 < quotas.session_seconds <= 3600


def test_a_relay_frame_over_the_admission_budget_is_refused_as_relay_error() -> None:
    handler = RendezvousHandler(relay_open_buckets=True)
    while handler.rate_limits.ops_ip.allow(DIALER_IP):
        pass

    connect = json.loads(_handle(handler, _connect_frame()))
    attach = _handle(handler, _frame("relay_attach", cid=CID, relay_id="0" * 32))

    assert (connect["type"], connect["error"]) == ("relay_error", "rate_limited")
    assert isinstance(attach, RelayHandoff) and attach.authorized is False


def test_one_source_cannot_fill_a_group_with_records() -> None:
    limits = ResourceLimits(
        max_peer_records=1000,
        max_limiter_keys=64,
        max_active_connections=8,
        max_active_connections_per_ip=8,
        max_records_per_group=10,
        max_records_per_bucket=100,
        max_records_per_source=3,
    )
    handler = RendezvousHandler(limits=limits, enforce_rate_limits=False)

    def register(index: int, ip: str) -> dict:
        raw = _frame(
            "register",
            cid=f"Src{index:018d}",
            cert_fp=CERT_FP,
            version="1.0.0",
            endpoints=[{"proto": "tcp", "host": "198.51.100.7", "port": 443}],
        )
        return json.loads(_handle(handler, raw, ip))

    assert [register(i, "2001:db8::1")["type"] for i in range(3)] == ["ack"] * 3
    # the whole /64 is one source
    assert register(3, "2001:db8::2")["error"] == "overloaded"
    assert register(3, "203.0.113.9")["type"] == "ack"
    assert register(0, "2001:db8::1")["type"] == "ack"  # a known key never grows the table
    handler.prune(1e12)
    assert register(4, "2001:db8::1")["type"] == "ack"


def test_detected_limits_keep_one_source_below_a_group() -> None:
    limits = ResourceLimits.detect()

    assert 64 <= limits.max_records_per_source < limits.max_records_per_group


async def _pair(registry, listener: Side, dialer_ip: str) -> tuple[Side, asyncio.Task, str]:
    dialer = Side()
    task = asyncio.create_task(
        registry.run(_connect(), reader=dialer.to_server, writer=dialer.writer, peer_ip=dialer_ip)
    )
    first = await dialer.line()
    relay_id = (await listener.line())["relay_id"] if first["type"] == "relay_ok" else ""
    return dialer, task, relay_id


@pytest.mark.asyncio
async def test_the_session_slots_left_for_one_source_shrink_as_the_node_fills() -> None:
    registry = _registry(quotas=RelayQuotas(64, 64, 64), attach_timeout=30.0)
    listener, listener_task = await _open_listener(registry)
    tasks = [listener_task]
    held = []
    for source in range(1, 3):
        count = 0
        while True:
            _dialer, task, relay_id = await _pair(registry, listener, f"198.51.100.{source}")
            tasks.append(task)
            if not relay_id:
                break
            count += 1
        held.append(count)

    assert 2 <= held[1] < held[0] < 16
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.asyncio
async def test_a_session_ends_at_its_duration_cap() -> None:
    registry = _registry(quotas=RelayQuotas(4, 2, 4, session_seconds=0.1))
    listener, listener_task = await _open_listener(registry)
    dialer, connect_task, relay_id = await _pair(registry, listener, DIALER_IP)
    acceptor = Side()
    attach_task = asyncio.create_task(
        registry.run(
            _attach(CID, relay_id),
            reader=acceptor.to_server,
            writer=acceptor.writer,
            peer_ip=LISTENER_IP,
        )
    )

    await asyncio.wait_for(connect_task, 2)

    assert dialer.writer.closed and acceptor.writer.closed
    listener_task.cancel()
    attach_task.cancel()
    await asyncio.gather(listener_task, attach_task, return_exceptions=True)
