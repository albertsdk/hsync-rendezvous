"""Black-box protected-bucket tests: uniform refusal, token auth, no oracle."""

from __future__ import annotations

import pytest
from harness import (
    RdvClient,
    derive_bucket_token,
    fetch_node_fingerprint,
    node_bucket_token,
    query_frame,
    random_cid,
    register_frame,
)


@pytest.mark.asyncio
async def test_anonymous_query_is_uniformly_refused(rendezvous_factory, bucket, group_key) -> None:
    # Given: a protected bucket provisioned with a group key
    handle = rendezvous_factory(protected=[bucket], keys={bucket: group_key})
    # When: an anonymous query is sent
    async with RdvClient(handle.port) as client:
        response = await client.exchange(query_frame(bucket, token=None))
    # Then: uniform token_required, empty peer list (no oracle)
    assert response["type"] == "response"
    assert response["error"] == "token_required"
    assert response["peers"] == []
    assert response["count"] == 0


@pytest.mark.asyncio
async def test_wrong_token_is_refused_like_missing(rendezvous_factory, bucket, group_key) -> None:
    # Given: a protected bucket provisioned with a group key
    handle = rendezvous_factory(protected=[bucket], keys={bucket: group_key})
    # When: a wrong token is sent
    async with RdvClient(handle.port) as client:
        response = await client.exchange(query_frame(bucket, token="0" * 64))
    # Then: indistinguishable from a missing token
    assert response["error"] == "token_required"
    assert response["count"] == 0


@pytest.mark.asyncio
async def test_correct_token_returns_peers(rendezvous_factory, bucket, group_key, rng) -> None:
    # Given: a protected bucket, its key, and a registered peer
    handle = rendezvous_factory(protected=[bucket], keys={bucket: group_key})
    token = await node_bucket_token(handle.port, group_key.encode("utf-8"), bucket)
    cid = random_cid(rng)
    # When: an authenticated register + query are sent
    async with RdvClient(handle.port) as client:
        await client.exchange(register_frame(cid, bucket, token=token))
        response = await client.exchange(query_frame(bucket, token=token))
    # Then: the peer is listed
    assert response["error"] is None
    assert response["count"] == 1
    assert response["peers"][0]["cid"] == cid


@pytest.mark.asyncio
async def test_register_without_token_creates_nothing(
    rendezvous_factory, bucket, group_key, rng
) -> None:
    # Given: a protected bucket and its key
    handle = rendezvous_factory(protected=[bucket], keys={bucket: group_key})
    token = await node_bucket_token(handle.port, group_key.encode("utf-8"), bucket)
    # When: an anonymous register is refused
    async with RdvClient(handle.port) as client:
        refused = await client.exchange(register_frame(random_cid(rng), bucket, token=None))
        assert refused["error"] == "token_required"
        # Then: a subsequent authenticated query still sees zero peers
        response = await client.exchange(query_frame(bucket, token=token))
    assert response["error"] is None
    assert response["count"] == 0


@pytest.mark.asyncio
async def test_a_token_bound_to_another_node_is_refused(
    rendezvous_factory, bucket, group_key
) -> None:
    # Given: two nodes protecting the same bucket with the same group key
    first = rendezvous_factory(protected=[bucket], keys={bucket: group_key}, instance="first")
    second = rendezvous_factory(protected=[bucket], keys={bucket: group_key}, instance="second")
    key = group_key.encode("utf-8")
    first_fp = await fetch_node_fingerprint(first.port)
    assert first_fp != await fetch_node_fingerprint(second.port)
    # When: the token the first node received is replayed on the second
    async with RdvClient(second.port) as client:
        replayed = await client.exchange(
            query_frame(bucket, token=derive_bucket_token(key, bucket, first_fp))
        )
        own = await client.exchange(
            query_frame(bucket, token=await node_bucket_token(second.port, key, bucket))
        )
    # Then: it is refused like any wrong token, while the node's own token works
    assert replayed["error"] == "token_required"
    assert own["error"] is None
