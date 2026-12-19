"""Black-box per-bucket tests: ``HSYNC_RENDEZVOUS_PROTECTED_BUCKETS`` gates some buckets.

The node is started with one bucket listed in the environment variable and one
left undeclared. Only public behaviour is observed — the CLI (env var, banner)
and the ``rdv/1`` wire protocol — so this file stays true for any implementation
(the future ``c/`` port runs it unchanged).
"""

from __future__ import annotations

import pytest
from harness import (
    RdvClient,
    node_bucket_token,
    query_frame,
    random_bucket,
    random_cid,
    register_frame,
)


@pytest.mark.asyncio
async def test_listed_bucket_requires_a_token(rendezvous_factory, bucket, group_key, rng) -> None:
    # Given: a node that gates ``bucket`` through the environment variable
    handle = rendezvous_factory(
        keys={bucket: group_key},
        env_extra={"HSYNC_RENDEZVOUS_PROTECTED_BUCKETS": bucket},
    )
    token = await node_bucket_token(handle.port, group_key.encode("utf-8"), bucket)
    cid = random_cid(rng)
    async with RdvClient(handle.port) as client:
        # When: register without a token, then with the derived token
        refused = await client.exchange(register_frame(cid, bucket))
        ack = await client.exchange(register_frame(cid, bucket, token=token))
        response = await client.exchange(query_frame(bucket, token=token))
    # Then: the gated bucket answers uniformly and admits the valid token
    assert refused["type"] == "response"
    assert refused["error"] == "token_required"
    assert ack["type"] == "ack"
    assert response["error"] is None
    assert response["count"] == 1
    assert response["peers"][0]["cid"] == cid


@pytest.mark.asyncio
async def test_unlisted_bucket_stays_open(rendezvous_factory, bucket, group_key, rng) -> None:
    # Given: ``bucket`` is gated, a different bucket is not declared
    open_bucket = random_bucket(rng)
    assert open_bucket != bucket
    handle = rendezvous_factory(
        keys={bucket: group_key},
        env_extra={"HSYNC_RENDEZVOUS_PROTECTED_BUCKETS": bucket},
    )
    cid = random_cid(rng)
    async with RdvClient(handle.port) as client:
        # When: an anonymous register/query goes to the undeclared bucket
        ack = await client.exchange(register_frame(cid, open_bucket))
        response = await client.exchange(query_frame(open_bucket))
    # Then: it is admitted without a token
    assert ack["type"] == "ack"
    assert response["error"] is None
    assert response["count"] == 1
    assert response["peers"][0]["cid"] == cid
