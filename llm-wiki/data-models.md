# Data models — `rdv/1` frames

The frames are defined once, as strict pydantic models, in
`hsync-common/hsync_common/protocol/rendezvous.py` (hsync-common ADR-0033). The node
imports them, the client builds with them, and `protocol-spec/rdv-1.schema.json`
plus the `fixtures/` vectors are generated from them (mirrored by
`hsync-common/scripts/sync_protocol_mirrors.py`). Field lists, defaults and
domains are read from the models and the spec, not from here. The C port
implements the same contract from the schema and vectors.

## Map

| Concept | Code | Role |
| --- | --- | --- |
| Client→node frames | `hsync-common/hsync_common/protocol/rendezvous.py::RdvFrame`, `RDV_FRAME_ADAPTER` | Discriminated union on `type`; validated from raw bytes in one pass; the node never guesses the kind from payload shape |
| Node→client frames | `hsync-common/hsync_common/protocol/rendezvous.py::RdvReply`, `RDV_REPLY_ADAPTER` | Used by the node to serialize replies and by the client to parse them |
| Field domains | `Cid`, `BucketName`, `BucketToken`, `AdvMac`, `CertificateFingerprint`, `RelayId`, `EndpointHost` in the same module | Shared grammars; a value outside its domain is an invalid frame (#26, #46) |
| Error domain | `RdvError` in the same module | Shared by node, client, Android mirror and fixture tests |
| Reply assembly | `python/src/hsync_rendezvous/core/wire.py::response_bytes`, `peer_fragment` | Hand-assembled `response` envelope around cached peer fragments; byte-identical to the model dump (pinned by test) |
| Record | `python/src/hsync_rendezvous/core/routing.py::PeerRecord` | RAM-only entry keyed `(cid, bucket, group)` |
| Table | `python/src/hsync_rendezvous/core/routing.py::RoutingTable` | Bounded registry; single event loop, no lock |
| Limiter | `hsync-common/hsync_common/ratelimit.py::TokenBucketLimiter` | Shared token bucket; `has_tokens` peek, LRU `max_keys`, `evict_stale`, `refund` |
| Ceilings | `python/src/hsync_rendezvous/core/resources.py::ResourceLimits` | Host-derived caps (records, per-bucket, per-group, per-source, limiter keys, connections, relay sessions) |
| Identity | `python/src/hsync_rendezvous/core/identity.py::NodeIdentity` | Cert + key; `fingerprint` is the `sha256:<hex>` leaf-DER digest clients pin |

## Invariants & gotchas

### Wire
- Models are `strict`, `extra="forbid"`, `frozen`; `protocol_version` is pinned to
  `rdv/1` (`PROTOCOL_VERSION_RDV`). A client omits absent optional fields; the node
  emits `null` for an absent nullable reply field (`response` keeps `error` and
  `retry_after` present as `null` because the black-box suite reads them).
- `leave` has no reply frame, so every refusal of a `leave` is a silent drop (#22, #45).
- Frames carry no payload-shape ambiguity: route on `type` only.

### Advisory peer fields (`capacity`, election advertisement, `adv_mac`, `endpoints`)
- All are **unauthenticated claims**, copied from `register` onto the record and
  echoed verbatim by `query`. The node never interprets or orders the sample by
  them (random sample, no self-promotion); authority is the data-plane handshake
  (`serve_slots`, certificate pinning) (#23, #31).
- `refresh` never creates or mutates them (except `connected`); a change requires a
  new `register`. This keeps the cached wire fragment valid for the record's lifetime (#81).
- `adv_mac` is shape-checked and relayed blind: the node holds no group key;
  verification is client-side. It stops one forged register on an open bucket from
  winning every keyed client's master election (#90).
- `reachable` is derived from `bool(endpoints)` at `register`, never trusted from
  the client: an endpoint-less register (first STUN register) is relayed with an empty
  endpoint list so a requester can tell a real master from a rendezvous-only entry (#24).
- Endpoints are relayed in order, capped (`MAX_RELAY_ENDPOINTS`) within a response
  byte budget (`MAX_RESPONSE_BYTES`) in `python/src/hsync_rendezvous/core/limits.py`;
  the requester prefers a host/LAN candidate (NAT without hairpin) (#40).

### Runtime state
- `PeerRecord` stores primitives, not models: endpoints as `(proto, host, port)`
  tuples, the pre-serialized peer fragment as `bytes`. The fragment is built at
  `register` (not on first query) and rebuilt in place only when `connected` changes (#65, #81).
- `RoutingTable.get` returns only active records: TTL expiry is the single authority
  for ownership, and `refresh` never revives an expired record (#45).
- `upsert` returns `False` above a global, per-bucket or per-`(bucket, group)` ceiling
  and the handler answers backpressure. The per-bucket cap exists because `group`
  is free-form: a per-group cap alone is defeated by rotating group names (#49).
- Secondary indexes (`_by_group`, `_by_cid`, `_pos`) hold a bare key for the
  singleton case and promote to list/set only for a second peer/group; every
  `remove`/`prune` path must discard dropped keys from `_by_cid` itself (a missed
  discard once raised `KeyError` on ghost keys) (#47, #82, #88).
- `sample` bounds its rejection loop and falls back to one linear pass; `prune`
  clears wholesale when the whole table expired; request-path pruning is budgeted
  (`REQUEST_PATH_PRUNE_BUDGET`) while the background sweep converges fully (#20, #46).
- Sampling uses `secrets.SystemRandom` (#46).

## See also
[architecture.md](architecture.md), [decisions.md](decisions.md),
`protocol-spec/rdv-1.md`, `fixtures/`.
