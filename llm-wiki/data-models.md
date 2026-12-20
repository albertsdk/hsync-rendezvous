# Data models — `rdv/1` frames

The `rdv/1` frames are defined once, as strict pydantic models, in
`hsync-common/hsync_common/protocol/rendezvous.py` (ADR-0033): the node imports
them, the client builds its requests with them, and the JSON Schema
`protocol-spec/rdv-1.schema.json` plus the conformance vectors in `fixtures/`
are generated from them. Every model is `strict=True, extra="forbid",
frozen=True`: no type coercion, an unknown field makes the frame invalid, and
`null` is accepted only for a nullable field. The future C tree implements the
same contract from the generated schema and vectors (`struct`s/`enum`s with an
explicit unknown-field rejection); this repository never defines frame shapes of
its own. `M` below stands for `hsync-common/hsync_common/protocol/rendezvous.py`.

## Common header

Every frame carries `{protocol_version, type, ...}`. `M::_Frame` is the shared
base: mandatory `type` discriminator plus `protocol_version` pinned to `rdv/1`
(`M::PROTOCOL_VERSION_RDV`). The node routes on `type` and never guesses the
frame kind from the payload shape.

## Frame inventory

| Frame | Direction | Model | Fields (beyond the header) |
|---|---|---|---|
| `register` | client → node | `M::RdvRegister` | `cid`, `bucket`, `group?`, `bucket_token?`, `cert_fp`, `version`, `capacity`, `endpoints[]`, `connected?`, `server_ready?`, `prefer_master?`, `never_master?`, `inbound?`, `epoch?`, `sync_direction?`, `adv_mac?` |
| `refresh` | client → node | `M::RdvRefresh` | `cid`, `bucket`, `group?`, `bucket_token?`, `connected?` |
| `leave` | client → node | `M::RdvLeave` | `cid`, `bucket`, `bucket_token?` |
| `query` | client → node | `M::RdvQuery` | `bucket`, `group?`, `bucket_token?`, `limit` (1–`M::QUERY_LIMIT_MAX`, default `M::QUERY_LIMIT_DEFAULT`) |
| `ack` | node → client | `M::RdvAck` | `observed_endpoint`, `ttl`, `server_time`, `retry_after?` |
| `response` | node → client | `M::RdvResponse` (bytes assembled by `python/src/hsync_rendezvous/core/wire.py::response_bytes`) | `peers[]`, `count` (`== len(peers)`), `ttl`, `error?` (`M::RdvQueryError`), `retry_after?` |
| `relay_listen` | client → node | `M::RdvRelayListen` | `cid`, `bucket`, `group?`, `bucket_token?` |
| `relay_ping` | client → node | `M::RdvRelayPing` | `cid`, `bucket` |
| `relay_connect` | client → node | `M::RdvRelayConnect` | `cid`, `bucket`, `target_cid`, `group?`, `bucket_token?` |
| `relay_attach` | client → node | `M::RdvRelayAttach` | `cid`, `bucket`, `relay_id`, `bucket_token?` |
| `relay_listening` | node → client | `M::RdvRelayListening` | `ttl` |
| `relay_incoming` | node → client | `M::RdvRelayIncoming` | `relay_id`, `cid`, `expires_in` |
| `relay_ok` | node → client | `M::RdvRelayOk` | `relay_id` |
| `relay_error` | node → client | `M::RdvRelayError` | `error` (`M::RdvError`: the `response` codes plus `relay_unavailable`), `retry_after?` |

`?` marks an optional field: a client omits it when absent, the node emits
`null` for an absent nullable reply field.

`capacity` (domain `0..M::CAPACITY_MAX`, default `0`) is the
**advisory service-capacity hint**: the number of concurrent peer-download reads the
peer declares it can serve (`0` = not a seeder). The handler copies it from
`register` onto the record and relays it in every `query` peer, but it is **not
authenticated and not authoritative** — the authoritative value is `serve_slots`
on the authenticated data-plane handshake (ADR 0030). `refresh` neither carries nor
mutates it, and the sample is never ordered by it.

`server_ready`/`prefer_master`/`never_master`/`inbound`/`epoch`/`sync_direction` are the
**election advertisement** (decision #31): the same values the client's mDNS TXT
record carries (SSOT: `hsync-common` `protocol.p2p`/`protocol.pairing`), copied from
`register` onto the record and echoed on every `query` peer so a rendezvous-discovered
peer ranks in the client's master election exactly like an mDNS-discovered one.
Defaults when a peer advertises none: `false`, `false`, `false`, `false`, `0`
(never served) and `bidirectional` (`M::SyncDirection`). The node never
interprets them, never orders the sample by them, and they are **not
authenticated** (the data plane authenticates identity by certificate pinning).
Like `capacity`, a changed value requires a new `register` — `refresh` never
mutates them. The optional `adv_mac` (`M::AdvMac`) is the group-key MAC over the
advertisement (decision #90): stored on `PeerRecord.adv_mac` and echoed verbatim,
never verified by the node.

`reachable` is derived from `bool(endpoints)` at `register` time: it is `true` only
for a peer that advertised at least one listen endpoint (it can act as a data-plane
server — a master **or** a read-only seeder). An endpoint-less register (the first
STUN register) is advertised with `reachable=false` and a single-element
**empty** `endpoints` list (the node only knows that peer's source port, not a
listen port a third party could dial). `refresh` never changes it; a
change requires a new `register`.

`RdvPeer.endpoints` relays the first
`python/src/hsync_rendezvous/core/limits.py::MAX_RELAY_ENDPOINTS` advertised
candidates, in order (decision #40); only a register that carried no endpoint at
all falls back to the observed source. Each relayed `host` is guaranteed dialable
(`M::EndpointHost`, enforced by `hsync_common.endpoint.is_valid_endpoint_host`:
routable IP literals or LDH names, no loopback/link-local/multicast/reserved), and
the whole response stays within
`python/src/hsync_rendezvous/core/limits.py::MAX_RESPONSE_BYTES`. The requester
tries the candidates, preferring a host/LAN one reachable from its own network, so
two peers behind the same NAT — where the public endpoint has no hairpin route —
still connect over the local path. The relayed list is advisory and
unauthenticated, like the other peer fields.

## Nested models

| Model | Owner | Fields |
|---|---|---|
| `M::Endpoint` | `RdvRegister.endpoints[]`, `RdvPeer.endpoints[]` | `proto` (`tcp`/`udp`), `host`, `port` |
| `M::ObservedEndpoint` | `RdvAck.observed_endpoint` | `proto`, `ip`, `port` (STUN-echo of the source) |
| `M::RelayId` | `RdvRelayAttach.relay_id`, `RdvRelayIncoming.relay_id`, `RdvRelayOk.relay_id` | 32 lowercase hex characters (16 random bytes, minted per pairing) |
| `M::RdvPeer` | `response.peers[]` | `cid`, `endpoints[]`, `cert_fp`, `bucket`, `group`, `version`, `capacity`, `reachable`, `server_ready`, `prefer_master`, `never_master`, `inbound`, `connected`, `epoch`, `sync_direction`, `adv_mac` — every field required except `group`/`adv_mac`, which are nullable (the node always writes them, `null` when absent) |

The client→node frames are dispatched in one pass by the discriminated union
`M::RdvFrame` and validated from raw bytes via `M::RDV_FRAME_ADAPTER`; the
node→client frames form the separate union `M::RdvReply` (`M::RDV_REPLY_ADAPTER`),
which the node uses only to serialize its replies and the client to parse them.

## Field domains

| Type / constant | Owner | Rule |
|---|---|---|
| `Cid` | `M::Cid` (pattern `hsync-common/hsync_common/ids.py::CID_PATTERN`) | 21 alphanumeric characters |
| `BucketName` | `M::BucketName` | canonical HSYNC bucket name (the `hsync_common.path_validation` grammar) — applied to every wire `bucket` |
| `Group` | `M::Group` | 1–128 characters, free-form |
| `BucketToken` | `M::BucketToken` | 64 lowercase hex characters, the full `HMAC-SHA256(key, "rdv/1-token" \|\| node_fp \|\| bucket)` digest (`hsync-common/hsync_common/protocol/rdv_tokens.py::derive_bucket_token`) — a token outside this domain is an invalid frame, not a failed-token attempt (decision #46) |
| `AdvMac` | `M::AdvMac` | 64 lowercase hex characters — shape-checked and relayed verbatim, never verified by the node (no key) |
| `CertificateFingerprint` | `M::CertificateFingerprint` | a full SHA-256 digest in the `hsync-common/hsync_common/protocol/pairing.py::parse_fingerprint` grammar |
| `BucketProto` | `M::BucketProto` | `Literal["tcp", "udp"]` |
| `CAPACITY_MAX` | `M::CAPACITY_MAX` | upper bound of the advisory `capacity` hint (`0` = not a seeder); mirrors `serve_slots` |
| `CONNECTED_MAX` | `M::CONNECTED_MAX` | upper bound of the advisory `connected` count (inside the exactly-representable integer range of a JSON number) |
| `EPOCH_MAX` | `hsync-common/hsync_common/protocol/p2p.py::EPOCH_MAX` | upper bound of the leadership term `epoch` (a Lamport counter, never a timestamp) |
| `RDV_DEFAULT_PORT` | `hsync-common/hsync_common/constants.py::RDV_DEFAULT_PORT` (rendezvous `cli.py` default; client bare-host default) | default UDP listener port (spec §Transport) |
| `RDV_PORT_SET` | `hsync-common/hsync_common/constants.py::RDV_PORT_SET` (rendezvous `--ports` recommended value; client `HSYNC_RENDEZVOUS_PORTS` fallback) | ordered recommended reachability set (canonical QUIC then DNS); see decision 57 |

## Runtime (non-wire) structures

| Structure | Location | Role |
|---|---|---|
| `PeerRecord` | `python/src/hsync_rendezvous/core/routing.py::PeerRecord` | RAM-only routing entry keyed `(cid, bucket, group)`; carries the observed source `ip` (record ownership), `capacity` (advisory hint), `expires_at` (TTL), the advertised endpoints as wire-agnostic `(proto, host, port)` tuples (`EndpointTuple`, `python/src/hsync_rendezvous/core/routing.py::EndpointTuple`) the verbatim `adv_mac` (or `None`) and a lazily-built cached `wire` fragment (`bytes | None`, the serialized `RdvPeer`) |
| `RoutingTable` | `python/src/hsync_rendezvous/core/routing.py::RoutingTable` | In-memory registry (`upsert`→`bool`/`remove`/`get`/`prune`/`sample`/`count`/`source_ips`); never persisted, single-thread (no lock: one event loop). `upsert` returns `False` above a host-derived `max_records` ceiling, a `max_records_per_bucket` ceiling (the one a registrant cannot rotate around, since `group` is free-form) or a `max_records_per_group` ceiling (so one sample cannot be saturated), so the handler can apply backpressure. `get` returns only an **active** record, so a TTL lapse frees the key and never revives through `refresh`. Backed by three secondary indexes — `_by_group` (bucket+group → the key tuple for a singleton group, or a list only on a second peer; O(1) `sample`), `_by_cid` (cid+bucket → the key tuple, or a set only for a multi-group peer; O(1) `remove`), `_pos` (key → list position for O(1) swap-remove, populated only while a group is a list) — plus the `_per_bucket` counter. `prune` rebuilds the indexes in bulk when ≥ 50% of records expire, else removes incrementally. |
| `TokenBucketLimiter` | `hsync-common/hsync_common/ratelimit.py` (imported directly by the daemon) | Shared in-memory token bucket SSOT (also used by `hsync-client`) for the per-IP/per-(IP, bucket) rate limits; `has_tokens` is a non-consuming peek used by the pre-parse malformed-frame gate; `max_keys` evicts the least-recently-used key on insert and `evict_stale` drops fully-refilled buckets, bounding key-state growth |
| `ResourceLimits` | `python/src/hsync_rendezvous/core/resources.py` | Host-derived ceilings (`max_peer_records`, `max_records_per_bucket`, `max_records_per_group`, `max_limiter_keys`, `max_active_connections`, `max_active_connections_per_ip`) from available RAM (the process's own cgroup limit, then `MemAvailable`, then sysconf) and CPU count; `detect()` is read-only/best-effort with a conservative fallback |
| `ConnectionGuard` | `python/src/hsync_rendezvous/core/guard.py` | Per-IP handshake budget + per-IP and process-wide open-connection caps, sized by `ResourceLimits`; checked before any handshake work, released on `ConnectionTerminated` |
| `NodeIdentity` | `python/src/hsync_rendezvous/core/identity.py` | Self-signed TLS identity (cert + ECDSA P-256 key). Persisted (`0600`/`0700`) by default via `load_or_create_identity`/`rotate_identity`, or built in memory by `make_identity` (`--ephemeral`). `expires_at` is the certificate `NotAfter`; `fingerprint` is the leaf-DER SHA-256 (`sha256:<hex>`), the trust anchor for client pinning (ADR-0034/ADR-0037) |

## Relationships

```
register/refresh ──► RdvRegister / RdvRefresh ──► RdvAck (STUN-echo + ttl)
query           ──► RdvQuery                    ──► response ──► RdvPeer[]
leave           ──► RdvLeave                    ──► (no reply frame)
```

`RdvPeer` is projected from a `PeerRecord` (wire `peer_fragment`,
`python/src/hsync_rendezvous/core/wire.py::peer_fragment`): the peer's first
`MAX_RELAY_ENDPOINTS` endpoints are relayed, falling back to the observed
source endpoint when the register carried none; `_query` then stops adding peers
once the `MAX_RESPONSE_BYTES` budget is spent. The projection depends only on the
record (the bucket comes from `PeerRecord.bucket`, never from the query), so
`register` materializes it with the `RdvPeer` serializer into `PeerRecord.wire`
(`bytes`, not the `RdvPeer` model) — a query only reuses the cached fragment, so
it never pays a first-touch rebuild. It is valid for the record's
lifetime because `register` always builds a fresh `PeerRecord` and `refresh` only
mutates `connected`/`expires_at` (`connected` **is** part of the projection, so a
refresh that changes it rebuilds `wire` in place; every other projected field is
copied from `register` and requires a fresh `register`/new `PeerRecord` to
change). The response envelope itself is assembled by the handler around the
fragments.
The `fixtures/rendezvous-*.json` vectors are generated from these models and
mirrored here by `hsync-common/scripts/sync_protocol_mirrors.py`; their drift and
validity are tested in `hsync-common`, and `tests/test_bb_rendezvous_conformance.py`
replays them against the running node.
