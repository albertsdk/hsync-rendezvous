"""Hand-assembled ``rdv/1`` reply serialization.

The response/ack envelopes carry only server-controlled values (a fixed protocol
version/type, integers, the ASCII ``RdvQueryError`` literal and the observed socket
endpoint), so they are assembled without a pydantic round-trip; peer fragments
are still produced by the pydantic adapter. Keeping the byte layout here (pure
functions) leaves ``RendezvousHandler`` focused on the matching logic, while the
byte-for-byte contract stays pinned by the handler tests.
"""

from __future__ import annotations

from hsync_common.protocol.rendezvous import (
    PROTOCOL_VERSION_RDV,
    BucketProto,
    Endpoint,
    RdvPeer,
    RdvQueryError,
)
from pydantic import TypeAdapter

from hsync_rendezvous.core.limits import MAX_RELAY_ENDPOINTS
from hsync_rendezvous.core.routing import PeerRecord

__all__ = [
    "ack_bytes",
    "peer_fragment",
    "response_bytes",
]

# Serializes one peer to bytes, so a record caches its response fragment
# (``PeerRecord.wire``) instead of the ``RdvPeer`` model.
_PEER_ADAPTER: TypeAdapter[RdvPeer] = TypeAdapter(RdvPeer)

# Pre-encoded once: the response envelope embeds it on every reply.
_PROTOCOL_VERSION_BYTES: bytes = PROTOCOL_VERSION_RDV.encode("ascii")


def response_bytes(
    *,
    ttl: float,
    peers: list[bytes],
    error: RdvQueryError | None,
    retry_after: int | None,
) -> bytes:
    """Assemble the response envelope around pre-serialized peer fragments.

    The envelope carries only server-controlled values (a fixed protocol
    version/type, integers, and the ASCII ``RdvQueryError`` literal), so it needs no
    JSON escaping; every peer fragment is still produced by the pydantic adapter
    (:func:`peer_fragment`). Byte-for-byte identical to the ``RdvResponse``
    model dump — pinned by ``test_response_bytes_match_the_pydantic_serializer``.
    """
    error_field = b"null" if error is None else b'"' + error.encode("ascii") + b'"'
    retry_field = b"null" if retry_after is None else str(retry_after).encode("ascii")
    return (
        b'{"protocol_version":"'
        + _PROTOCOL_VERSION_BYTES
        + b'","type":"response","peers":['
        + b",".join(peers)
        + b'],"count":'
        + str(len(peers)).encode("ascii")
        + b',"ttl":'
        + str(int(ttl)).encode("ascii")
        + b',"error":'
        + error_field
        + b',"retry_after":'
        + retry_field
        + b"}"
    )


def ack_bytes(
    *,
    ttl: float,
    peer_ip: str,
    peer_port: int,
    proto: BucketProto,
    server_time: str,
) -> bytes:
    """Assemble the STUN-echo ``ack`` for the observed source endpoint.

    ``proto`` is the transport the frame arrived on: the client uses the observed
    host (with its own p2p listen port) as a fallback candidate. Hand-assembled
    like :func:`response_bytes`: the envelope is server-controlled and the
    observed ip/port come from the socket, so a pydantic round-trip would only
    re-validate already-trusted values. Byte-identical to the model dump — pinned
    by ``test_ack_bytes_match_the_pydantic_serializer``.
    """
    proto_bytes: bytes = proto.encode("ascii")
    return (
        b'{"protocol_version":"' + _PROTOCOL_VERSION_BYTES + b'","type":"ack","observed_endpoint":'
        b'{"proto":"'
        + proto_bytes
        + b'","ip":"'
        + peer_ip.encode("ascii")
        + b'","port":'
        + str(peer_port).encode("ascii")
        + b'},"ttl":'
        + str(int(ttl)).encode("ascii")
        + b',"server_time":"'
        + server_time.encode("ascii")
        + b'","retry_after":null}'
    )


def peer_fragment(record: PeerRecord) -> bytes:
    """Relay the peer's advertised candidate endpoints.

    The first :data:`MAX_RELAY_ENDPOINTS` advertised candidates are relayed
    verbatim and in order. A register that advertised none (the first STUN
    register) is relayed with an empty list and ``reachable=false``: the node
    knows only the peer's *source* port for that connection, which is not a
    listen port a third party could dial, so inventing a candidate would only
    send other peers at a dead endpoint. The advisory fields (``capacity``,
    ``reachable`` and the election advertisement) share one projection so they
    cannot drift; the whole record is relayed verbatim and never interpreted.

    The bucket comes from the record itself: a sample only ever contains records
    of the queried bucket, so the projection depends on the record alone — that
    is what lets ``register`` materialize it once instead of the first query
    paying the pydantic rebuild (~6 µs) per sampled peer.

    Returns the pre-serialized JSON fragment (not the ``RdvPeer`` model), so the
    record caches bytes — see ``PeerRecord.wire``.
    """
    cached = record.wire
    if cached is not None:
        return cached
    endpoints = [
        Endpoint(proto=proto, host=host, port=port)
        for (proto, host, port) in record.endpoints[:MAX_RELAY_ENDPOINTS]
    ]
    peer = RdvPeer(
        cid=record.cid,
        endpoints=endpoints,
        cert_fp=record.cert_fp,
        bucket=record.bucket,
        group=record.group,
        version=record.version,
        capacity=record.capacity,
        connected=record.connected,
        reachable=record.reachable,
        server_ready=record.server_ready,
        prefer_master=record.prefer_master,
        never_master=record.never_master,
        inbound=record.inbound,
        epoch=record.epoch,
        sync_direction=record.sync_direction,
        adv_mac=record.adv_mac,
    )
    fragment = _PEER_ADAPTER.dump_json(peer)
    record.wire = fragment
    return fragment
