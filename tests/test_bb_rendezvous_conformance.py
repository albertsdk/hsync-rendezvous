"""Black-box conformance: the node honours the shared ``rdv/1`` vectors.

``fixtures/rendezvous-*.json`` are the generated conformance vectors every
implementation replays: the valid request frames must be answered, and every
request-direction entry of ``rendezvous-invalid-frames.json`` must be dropped
silently (no reply, stream kept open), exactly like any other malformed frame.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from harness import RdvClient, query_frame

_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


def _fixture(name: str) -> dict:
    return json.loads((_FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


_INVALID_REQUESTS = [
    vector
    for vector in _fixture("rendezvous-invalid-frames")["frames"]
    if vector["direction"] == "request"
]


@pytest.mark.asyncio
async def test_valid_request_vectors_are_answered(rendezvous_factory) -> None:
    # Given: a fresh node
    handle = rendezvous_factory()
    async with RdvClient(handle.port) as client:
        # When: the valid register and query vectors are sent
        ack = await client.exchange(_fixture("rendezvous-register"))
        response = await client.exchange(_fixture("rendezvous-query"))
    # Then: each gets its reply, and the register is relayed back verbatim
    assert ack["type"] == "ack"
    assert response["type"] == "response" and response["error"] is None
    register = _fixture("rendezvous-register")
    relayed = [peer for peer in response["peers"] if peer["cid"] == register["cid"]]
    assert relayed and relayed[0]["adv_mac"] == register["adv_mac"]


@pytest.mark.asyncio
async def test_every_invalid_request_vector_is_dropped_silently(rendezvous_factory) -> None:
    # Given: a fresh node and every invalid request vector, then one valid query
    assert _INVALID_REQUESTS, "the conformance fixture carries no request vectors"
    handle = rendezvous_factory()
    probe = query_frame("conformance")
    payload = "".join(json.dumps(v["frame"]) + "\n" for v in _INVALID_REQUESTS)
    async with RdvClient(handle.port) as client:
        reader, writer = await client.open_stream()
        try:
            # When: they are pipelined on one stream
            writer.write((payload + json.dumps(probe) + "\n").encode("utf-8"))
            await writer.drain()
            first = json.loads(await asyncio.wait_for(reader.readline(), timeout=5.0))
        finally:
            writer.close()
    # Then: no invalid vector produced a line; the first reply answers the query
    assert first["type"] == "response"
    assert first["error"] is None
