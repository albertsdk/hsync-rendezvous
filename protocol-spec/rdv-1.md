# HSYNC Rendezvous — wire protocol `rdv/1`

> The behaviour of the rendezvous wire protocol, shared by **all** language
> implementations (`python/`, future `c/`). Do not fork this spec into
> any implementation directory. Frame **shapes** are defined by the
> `hsync-common` models and the generated artifacts below (§Frame contract); this
> document specifies what the node does with them.

## Transport

Two interchangeable transports carry the **same** `rdv/1` framing:

- **QUIC/UDP** (primary): default port **443** (the shared `RDV_DEFAULT_PORT`),
  with an optional multicasting RETRY + address-validation token.
- **TLS/TCP** (equivalent alternative): the **same** ports and the same TLS 1.3
  identity, for a client network whose egress blocks UDP. One TCP connection
  carries one session (several frames may be pipelined on it: the server keeps
  reading until the client's EOF, so the client opens and closes); a relay
  `relay_attach` is a fresh connection, like every other session.

Both transports are served on the same port (any port is selectable with
`--listen-port`, and a recommended reachability set (`RDV_PORT_SET`, 443 + 53)
with `--listen-ports`) and can be disabled per node (`--no-udp`/`--no-tcp`;
disabling both is a configuration error). **One process, one in-memory routing
table**: every listener — every port on either transport — shares the same table,
so a peer registered via one port/transport is visible to a query on another;
state sharding across processes is forbidden (it would break rendezvous).

Transport choice is a **client policy**, not a wire property: `auto` races QUIC
and TLS/TCP per endpoint (QUIC preferred) and memoizes the winner; `quic`/`tcp`
use one transport only. The trust model is unchanged: one pin keyed by
`(host, port)`, shared by both transports.

- **Redundancy is client-side, never server-side**: the tables of two different
  nodes are independent and the protocol has no frame that copies one into the
  other. A client MAY therefore lease and query **several** independent nodes
  (one `register`/`refresh`/`query` cycle per node) and merge the samples it
  gets back; a peer seen through one node is then visible through any other the
  client can reach, while each node keeps its single RAM-only table. The union
  is client state, not protocol state: a peer registered on node A is *not*
  visible to a client that only reaches node B, and an implementation MUST NOT
  pretend otherwise (no re-publication of another peer's record, which would
  also break the source-IP ownership rule in §Auth).
- TLS 1.3 on both transports: the exchanged peer list is not readable by ISPs.
- ALPN `hsync-rdv/1` on both, enforced in both directions (a client offering no
  ALPN or a different token is refused; Python's server-side ALPN does not abort
  on a missing overlap, so the server closes such a connection explicitly).
- NDJSON payloads (one JSON object per line) over a reliable ordered byte stream
  (a QUIC bidirectional stream, or a TCP connection); a client may pipeline
  several frames back-to-back and the server answers each frame in order.
- **Every frame** carries the common header `{protocol_version, type, ...}`;
  the server routes on `type` and rejects anything else (rigid validator).

## STUN endpoint discovery (UDP)

The **QUIC/UDP** listener also answers **STUN** (RFC 5389) on the same socket, so a
peer learns the server-reflexive address of the UDP socket it will punch from
*before* it owns a QUIC connection. TLS/TCP has no equivalent: a peer behind NAT
needs no inbound observation on a stream it initiated.

- **Demultiplexing**: a datagram whose first two bytes are `0x00 0x01` (binding
  request), whose bytes 4–7 are the magic cookie `0x2112A442`, whose attribute
  length is a multiple of four and within the node's bound
  (`python/src/hsync_rendezvous/core/limits.py::STUN_MAX_REQUEST_BYTES`), and that has
  no trailing bytes is STUN; everything else goes to the QUIC stack unchanged. The
  check runs **before** aioquic's connection-id demultiplexing (a binding request
  has no connection id to route on).
- **Request**: exactly the 20-byte header (type `0x0001`, length, magic cookie,
  random 12-byte transaction id) plus attributes, none of which the node reads.
- **Response**: type `0x0101`, the **same** transaction id, one
  `XOR-MAPPED-ADDRESS` (0x0020) attribute computed from the datagram's source
  endpoint — family `0x01` IPv4 (32-byte answer) or `0x02` IPv6 (44-byte answer),
  XOR against the magic cookie, and the transaction id too for IPv6. An
  IPv4-mapped IPv6 source (`::ffff:a.b.c.d`) is answered as IPv4.
- **No authentication**: no `MESSAGE-INTEGRITY`, no `FINGERPRINT`. The answer
  reveals only the requester's own endpoint, so it grants no information about
  other peers, buckets or the node.
- **Bounded**: a per-source token bucket (`STUN_RATE_PER_SECOND` /
  `STUN_BURST_PER_IP` / `STUN_MAX_TRACKED_IPS` in
  `python/src/hsync_rendezvous/core/limits.py`) is the amplification ceiling (20-byte
  request → 32-byte answer). Over budget the datagram is dropped **silently**
  (never answered, never handed to QUIC).
- **Toggle**: `--no-stun` (`HSYNC_RENDEZVOUS_STUN=0`) disables the responder, and
  a binding request is then dropped as any unparseable UDP datagram. The default
  is on: the direct data plane needs it.

## Address validation

- Server requires QUIC `RETRY` + `address_validation_token` before allocating connection state (anti-amplification).
- On TLS/TCP the per-IP connection guard is charged in the accept callback **before the TLS handshake and before any byte is read**; a refused IP is aborted with no handshake work and zero bytes consumed, so the address-validation guarantee holds on both transports.
- Per-IP token bucket: 20 req/s (burst 400). Additional per-IP and per-`(IP, bucket)` limits in §Auth.
- Connection guard: 30 handshakes/s (burst 400) per IP, a per-IP cap and a process-wide cap on simultaneously-open connections, checked before any connection state or handshake work exists: over QUIC an Initial that would open a connection is admitted first, and a refused one is dropped in silence (no `CONNECTION_CLOSE`). Counts are tracked per transport while the process-wide cap spans both; a TLS/TCP relay-attach connection whose `relay_attach` matches a pending session is exempted (bounded instead by the relay session quotas) — `relay_connect`/`relay_listen` stay charged. The sustained rate is the per-source CPU bound (a handshake is the only work the guard cannot refuse for free); the burst is what a cold start costs, because a client opens one connection per exchange and a whole NAT umbrella starts at once.
- Buffered bytes are bounded on both transports, and NDJSON frames are capped at 8 KiB. Over QUIC, receive credit follows what the node has **read**: a request stream holds at most **32 KiB** unread, a stream handed off to the relay at most **128 KiB**, and one connection at most **4 MiB** across its streams; a writer pauses while **128 KiB** of a stream is unacknowledged, so a slow receiver holds the sender back. The TLS/TCP stream reader is capped at 32 KiB and relies on TCP flow control.
- **Closing a stream** (end of a session, a refusal, a dropped frame, a stream over the per-connection cap) sends FIN and, unless the peer already finished, `STOP_SENDING`; bytes that arrive afterwards are discarded. A closed stream whose bytes the peer has not acknowledged within 10 s is reset.
- Idle connections are dropped after 30 s (QUIC idle timeout; an idle read timer on TLS/TCP).
- **Source key**: every per-IP budget (connection guard, rate limits, relay session quota, STUN replies) is keyed by the IPv4 address or, for IPv6, by its **/64** network (an IPv4-mapped IPv6 address counts as the IPv4 address it carries): a host can use any address of its /64, so a per-address key would give it a fresh budget per address. Record ownership is not a budget: it stays bound to the exact observed address.
- **Request-phase deadlines** (both transports): a frame must be complete within 10 s of its first byte, and the NDJSON request phase of a session — every frame and reply before a relay hand-off — is closed 60 s after it started (`python/src/hsync_rendezvous/core/limits.py::FRAME_READ_TIMEOUT`, `SESSION_TIMEOUT`). The idle timer restarts on every byte, so without them a peer trickling bytes, or pacing frames under the idle timer, would hold a session forever. A client exchanges one frame per session, so it never reaches either bound; a relay session is bounded by its own idle timeout and quotas instead.

## Trust & identity (ADR-0034)

- The node presents a **self-signed** TLS certificate (ECDSA P-256 key by
  default; RSA/Ed25519 identities remain loadable).
- **Fingerprint** = SHA-256 of the leaf certificate DER, lowercase hex; canonical
  form `sha256:<hex>`. It is the same domain as the `cert_fp` field carried in
  frames, so a client-side pin and a relayed peer `cert_fp` are directly
  comparable. `cert_fp` accepts `sha256:<hex>`, bare hex or separator-grouped
  hex, and any value that does not normalize to a full SHA-256 digest makes the
  frame invalid — a peer can never publish a fingerprint that a pin could not
  compare.
- **Publication is out-of-band**: `identity show`, the startup banner and the
  service units print the fingerprint; the operator distributes it to clients
  (it is never sent by the node on the wire, so it cannot be learned from the
  protocol itself).
- **Verify before frame (client obligation)**: a client MUST establish the
  certificate fingerprint — via an explicit `--rendezvous-server-fingerprint` pin, the
  opt-in `--rendezvous-server-tofu` store, or an SSH-style confirmation prompt (the
  client-side default) — **before** writing any frame. The
  `bucket_token` travels inside the frames and is bound to that certificate
  (§Auth), so trust is decided pre-write; a mismatch closes the connection with
  zero application bytes sent.
- **Identity persists by default**: the node keeps a self-signed ECDSA P-256
  key+cert (created on first run, reused afterwards) so the fingerprint is stable
  across restarts and rotatable with `identity rotate`; `run --ephemeral` keeps
  the identity in memory instead (no identity file is written). The key+cert is
  the node's only on-disk artifact — never peer data (the no-log invariant is
  unchanged).
- **Rotation**: a client accepts up to two pins (old + new) during the rotation
  window; the trust store records whichever matched. `identity rotate` keeps the
  existing DNS/IP SANs, adds any `--public-host` names, and prints the new
  fingerprint.
- No wire change: `protocol_version` stays `rdv/1` — trust is a transport-layer
  concern layered on the unchanged frame contract.

## Frame contract

Every frame is defined once, as a strict model in `hsync-common`
(`hsync_common/protocol/rendezvous.py`), used by both the client and the Python
node. Two artifacts are generated from those models and mirrored into this
repository; they are what any other implementation conforms to:

| Artifact | Path |
|---|---|
| JSON Schema of every request and reply | [`rdv-1.schema.json`](rdv-1.schema.json) |
| Golden frames, one valid frame per type | [`../fixtures/rendezvous-*.json`](../fixtures/) |
| Invalid-frame vectors (each a valid frame with one mutation, tagged `request`/`reply`) | [`../fixtures/rendezvous-invalid-frames.json`](../fixtures/rendezvous-invalid-frames.json) |

Both are regenerated in `hsync-common` (`scripts/sync_protocol_mirrors.py`) and
never edited here. A node conforms when it answers every valid request vector
and silently drops every invalid one (the black-box suite replays them).

Typing rules (the schema encodes them; the vectors exercise them):

- **No coercion**: JSON types are never converted — `1` is not `true`, `"5"` is
  not `5`, `true` is not `1`.
- **No undeclared field**: an unknown field makes the frame invalid.
- **`null` means absent, and only where a field is nullable**: `group`,
  `bucket_token`, `connected` (requests), `adv_mac`, `error` and `retry_after`.
  Clients omit an absent value; the node writes it as `null`. Fields with a
  default (`capacity`, `endpoints`, the election advertisement, `limit`) are
  never nullable.
- A frame validates whole or is rejected whole; `count` must equal the number of
  `peers`.

## Frames (client → server on one stream)

| Frame | Payload |
|---|---|
| `register` | `{protocol_version:"rdv/1", type:"register", cid, bucket, group?, bucket_token?, cert_fp, version, capacity?, endpoints?:[{proto:"tcp"\|"udp", host, port}], connected?, server_ready?, prefer_master?, never_master?, inbound?, epoch?, sync_direction?, adv_mac?}` |
| `refresh` | `{protocol_version:"rdv/1", type:"refresh", cid, bucket, group?, bucket_token?, connected?}` |
| `leave` | `{protocol_version:"rdv/1", type:"leave", cid, bucket, bucket_token?}` |
| `query` | `{protocol_version:"rdv/1", type:"query", bucket, group?, bucket_token?, limit?}` |
| `relay_listen` | `{protocol_version:"rdv/1", type:"relay_listen", cid, bucket, group?, bucket_token?}` (§Data relay) |
| `relay_ping` | `{protocol_version:"rdv/1", type:"relay_ping", cid, bucket}` (§Data relay) |
| `relay_connect` | `{protocol_version:"rdv/1", type:"relay_connect", cid, bucket, target_cid, group?, bucket_token?}` (§Data relay) |
| `relay_attach` | `{protocol_version:"rdv/1", type:"relay_attach", cid, bucket, relay_id, bucket_token?}` (§Data relay) |

## Frames (server → client)

| Frame | Payload |
|---|---|
| `ack` | `{protocol_version:"rdv/1", type:"ack", observed_endpoint:{proto:"udp"\|"tcp", ip, port}, ttl, server_time, retry_after?}` (STUN-echo; `proto` is the transport the frame arrived on) |
| `response` | `{protocol_version:"rdv/1", type:"response", peers:[{cid, endpoints:[{proto:"tcp"\|"udp", host, port}], cert_fp, bucket, group?, version, capacity, connected, reachable, server_ready, prefer_master, never_master, inbound, epoch, sync_direction, adv_mac?}], count, ttl, error?, retry_after?}`; a refusal is `{…, peers:[], count:0, ttl, error:"token_required"\|"rate_limited"\|"overloaded", retry_after?}` |
| `relay_listening` | `{protocol_version:"rdv/1", type:"relay_listening", ttl}` (§Data relay) |
| `relay_incoming` | `{protocol_version:"rdv/1", type:"relay_incoming", relay_id, cid, expires_in}` (§Data relay) |
| `relay_ok` | `{protocol_version:"rdv/1", type:"relay_ok", relay_id}` (§Data relay) |
| `relay_error` | `{protocol_version:"rdv/1", type:"relay_error", error:"token_required"\|"rate_limited"\|"overloaded"\|"relay_unavailable", retry_after?}` (§Data relay) |

## Data relay

Two peers that no inbound NAT mapping reaches (carrier-grade NAT, a hotspot
behind a carrier, a guest network) can still run the `p2p/3` data plane: the node
pairs them and forwards their bytes, which stay **opaque** end to end. The node
never terminates or inspects the payload, so content, file names and credentials
remain invisible to it, and the peers keep authenticating each other by
certificate pinning. Inside the paired stream the two peers multiplex their
several loopback connections (REST + WSS) over the one session with a private
per-stream framing layer the node never parses. What the node necessarily
observes is the pairing (`cid` ↔ `cid`) and the volume. In this section "stream"
is transport-relative: a QUIC bidirectional stream, or — over TLS/TCP — a
dedicated connection, since one TCP connection carries one session (so the relay
listener's control "stream" and each attach are separate connections).

- **Token-gated buckets by default**: a node relays the protected buckets (every
  bucket of a private node). `relay_listen`/`relay_connect` for an open bucket is
  answered `relay_error{error:"relay_unavailable"}` unless the operator opens the
  relay with `--relay-open-buckets`. A node started with `--no-relay` is
  discovery-only: every `relay_listen`/`relay_connect` gets the same answer and
  no relay state is ever created.
- **Listener** (the peer that serves — the p2p master): opens one stream, sends
  `relay_listen`, receives `relay_listening`. That stream is the **control**
  stream of the registration: the node pushes one `relay_incoming` per requester,
  and the peer answers with `relay_ping` lines (no reply) to keep the control
  connection alive while no session runs (over QUIC it keeps the QUIC connection
  from idling out; over TLS/TCP it keeps the same stream from the idle timer).
  Listeners are keyed `(cid, bucket, group)`, like the routing record; a second
  `relay_listen` for the same key from the record's owner replaces the previous
  control stream.
- **Requester**: opens a **fresh** stream and sends `relay_connect` with the
  `target_cid` it wants to reach and the `group` it discovered it in (only the
  listener of that `(target_cid, bucket, group)` is reached). The node answers `relay_ok{relay_id}` on that
  same stream; from that byte on the stream is opaque in both directions. A
  refusal is `relay_error` followed by a close.
- **Attach**: for each `relay_incoming`, the listener opens a **fresh** stream
  whose first line is `relay_attach{relay_id}`; every following byte is opaque.
  The node bridges the two streams with a fixed 64 KiB buffer and `drain()` on
  both sides, which over QUIC waits for the peer's acknowledgements within the
  bounds of §Address validation, so backpressure reaches the real sender.
- **Authorization**: `relay_listen` is accepted only for a **live**
  `(cid, bucket, group)` record its sender owns (the same source-IP-or-token rule
  `register` uses); without such a record the frame is silently dropped, so a
  peer cannot open a relay in another peer's name, not even under a group the
  victim never registered in; `relay_connect`,
  `relay_attach` and `relay_listen` all carry the optional `bucket_token` and are
  refused uniformly (`token_required`) on protected/private buckets;
  `relay_attach` must also match the `relay_id`, the listener `cid`/`bucket` and
  the listener's source IP, and an unknown `relay_id` attaches to nothing.
- **Bounds**: `relay_id` is 16 random bytes (32 lowercase hex). A session the
  listener does not attach within `expires_in` is dropped. Sessions are capped
  globally, per source and per bucket (host-derived, answered with
  `overloaded`); a source's share is also at most an eighth of the free slots
  (never below two), so a few sources cannot take them all. They are throttled
  to an operator-set aggregate byte rate — a hard cap however many sessions run,
  shared equally among the requester sources (IPv4 address or IPv6 /64)
  currently relaying, so a source with many sessions gets no more than one with
  a single session. A session is closed after **4 GiB** forwarded or **3600 s**
  (operator-set, `0` removes a cap), after which the requester pairs again, and
  once idle (no bytes either way for the configured idle timeout).
  `relay_connect` is rate-limited per `(IP, bucket)` like `query`,
  `relay_listen` like `register`; a refusal of either, the per-IP admission
  included, is a `relay_error`, and a refused `relay_attach` is closed without a
  reply.
- **Stream budget**: a listener connection holds its control stream plus one
  stream per relayed session; the per-connection stream cap therefore covers
  `MAX_SESSIONS_PER_CONNECTION + MAX_RELAY_STREAMS_PER_CONNECTION`.
- **No-log unchanged**: relay counters are aggregates only (sessions, bytes); no
  CID, bucket, IP or port is written anywhere, and an idle control stream is the
  only thing a listener keeps open.

## Rules

- **No targeted requests**: the schema rejects unknown fields; there is no field for a file path/hash. Agnostic by construction.
- `type` is mandatory: the frame kind is declared, never guessed from the payload.
- **CID**: `^[A-Za-z0-9]{21}$` full-match.
- **Group**: 1–128 characters (absent = no group).
- **Bucket name**: the canonical HSYNC bucket name shared by client, server and
  desktop (`hsync-common` SSOT, `hsync_common.path_validation.is_valid_bucket_name`):
  1–63 characters, alphanumeric with `-` and `_` allowed only in the middle
  (never leading or trailing). It is the same sync bucket the data plane uses,
  so a value outside that rule makes the frame invalid and it is silently
  dropped.
- **Anonymous `query`**: on an open node anyone with bucket (+group) can list peers; privacy via optional `bucket_token`. On a private node every query must carry a valid token (see §Auth).
- **No-log**: no timestamps/IPs written to disk anywhere in this path.
- Malformed, unknown-`type` or oversized frames are silently dropped (no oracle, no log). An IP that exhausts its malformed-frame budget is dropped before the parser runs, so a parse flood costs no event-loop CPU.
- `refresh` never creates a record: an unknown CID is dropped so the client falls back to `register`.
- **`capacity` (advisory service-capacity hint)**: integer `0..32`, default `0`, carried on `register` and echoed in every `query` peer. It is the number of concurrent peer-download reads the peer declares it can serve right now (`0` = not a seeder). The rendezvous copies it onto the record and relays it, but it is **not authenticated** and **not authoritative**: the authoritative value is `serve_slots` on the authenticated data-plane handshake (ADR 0030). The requester may use it only to pre-size concurrency and to skip `capacity=0` peers — never to exclude a live seeder. The rendezvous must **not** order the sample by `capacity` (the sample stays random, so a self-declared value cannot buy priority). `refresh` does not carry `capacity` and never mutates it; a changed value requires a new `register`.
- **`reachable`**: derived from `bool(endpoints)` at `register` time — `true` iff the peer advertised at least one listen endpoint (it can act as a data-plane master). A register that carries no endpoint (e.g. the first STUN register, before the public TCP endpoint is known) is advertised with `reachable=false` and an **empty** `endpoints` list: the node only knows that peer's source port, which is not a listen port a third party could dial, so there is no candidate to relay. A requester must not treat it as a master. `refresh` never changes `reachable`.
- **`endpoints` (candidate list)**: the `query` response relays the peer's first **four** declared `endpoints[]`, in order (advisory, unauthenticated). When the peer advertised none, the list is empty (with `reachable=false`). Each `host` must be a **dialable host** — an IPv4/IPv6 literal or a DNS name, with no control characters, path separators, empty or over-long labels, and, when it is an IP literal, routable (unspecified, loopback, link-local, multicast and reserved ranges are rejected; private LAN ranges are valid) — and a value outside that grammar makes the frame invalid. The requester must try the candidates (preferring a host/LAN candidate reachable from its own network) and fall back to the next on failure, so peers behind the same NAT — where the public endpoint is unreachable (no NAT hairpinning) — still connect over the local path. The advertised order is the peer's preference for external reachability; the requester's own-network priority is a client-side policy.
- **`connected` (advisory connected count)**: a non-negative integer `0..2^53` (inside the exactly-representable integer range of a JSON number) carried on `register` and `refresh` and echoed verbatim on every `query` peer (so peers can display group presence without a data-plane round-trip); `refresh` may update it (the only advisory value `refresh` is allowed to change). The node never interprets it.
- **Election advertisement (`server_ready`, `prefer_master`, `never_master`, `inbound`, `epoch`, `sync_direction`)**: the same values the client's mDNS TXT record carries (SSOT: `hsync-common` `protocol.p2p` / `protocol.pairing`), relayed verbatim from `register` onto the record and echoed on **every** `query` peer. Defaults when a peer advertises none: `false`, `false`, `false`, `false`, `0` and `bidirectional`. They let a rendezvous-discovered peer take part in the client's master election exactly like an mDNS-discovered one: `server_ready` marks the serving incumbent (which outranks a newcomer, even a `prefer_master` one), `prefer_master`/`never_master` are the operator election inputs (`never_master` nodes are not electable), `inbound` marks a node with a confirmed externally dialable endpoint (it serves without the relay and outranks a relay-only node), `epoch` is the **leadership term** — a decimal integer `0..2^53`, bumped by one
  when the peer starts serving, exactly like a Raft term: between two serving
  incumbents the higher term keeps the role, so a partition heal has a
  deterministic winner (ADR-0055 in `hsync-common`) — and `sync_direction`
  expresses the bidirectional preference. No field is a timestamp: the election
  never reads a clock (ADR-0054 in `hsync-common`). The node never interprets them, never orders the sample by them, and they are **not authenticated by the node**: a peer may claim any value, and the data plane authenticates its identity by certificate pinning. Like `capacity`, a changed value requires a new `register` — `refresh` never mutates them.
- **`adv_mac` (advertisement MAC)**: optional, 64 lowercase hex characters — `HMAC-SHA256` keyed with the client's group key over `cid`, `bucket`, `group`, `cert_fp` and the election advertisement (construction and vectors: `hsync-common` `protocol.rdv_tokens::advertisement_mac`, fixture `p2p-rendezvous-adv-mac.json`). The node never holds the key: it checks only the shape (any other value makes the `register` invalid), copies it verbatim onto the record and echoes it on every `query` peer (`null` when the peer sent none); `refresh` never changes it. A client holding the group key honours a rendezvous peer's election advertisement only when the MAC verifies; otherwise it treats the peer as non-electable (`server_ready`/`prefer_master`/`inbound` `false`, `never_master` `true`, `epoch` `0`), so a forged `register` on an open bucket cannot win the master election.

## Auth — bucket tokens: protected buckets and private nodes

- `bucket_token = HMAC-SHA256(group_key, "rdv/1-token" || node_fp || bucket)` hex (64 characters), optional on every client frame. `node_fp` is the 32-byte SHA-256 of the DER certificate the node presents on the connection (the identity in §Transport), `bucket` its UTF-8 bytes. Construction and vectors: `hsync-common` `protocol.rdv_tokens::derive_bucket_token`, fixture `p2p-rendezvous-bucket-token.json`. The client's group key is the raw `HSYNC_P2P_KEY`, or the 64-hex key derived from `HSYNC_P2P_PASSPHRASE`; the node always consumes the raw key. The wire grammar is enforced by the frame models in **every** implementation: a value that is not exactly 64 lowercase hex characters makes the frame invalid (silently dropped, budgeted by the malformed-frame limit below) — never a failed-token attempt.
- **Node binding**: the token is valid on one node identity only, so a node that receives it (or anyone who reads it there) cannot replay it on another node that shares the group key. The node accepts the token of any identity it serves on (one per listener; a node with a persistent identity has exactly one), and refuses a gated bucket until a listener's identity is known.
- **Token on demand (client obligation)**: a client MUST NOT send a token to a node that has not asked for one. It sends its frames without a token; on a `token_required` refusal it repeats the exchange once with the token derived from the certificate it verified on that connection, and keeps sending the token to that node from then on. An open node therefore never sees anything derived from the group key.
- **Group-key strength**: the key is the token's only entropy, so the node's key source enforces at least 32 characters (`MIN_GROUP_KEY_CHARS`). A client may instead supply `HSYNC_P2P_PASSPHRASE` (at least 12 characters), which it derives to the same 64-hex key; the node always consumes the derived key. A shorter key is a configuration error (exit code 2), never a weaker deployment. A node that asks for a token receives a value against which guesses of the key can be checked offline, so a group should give a node it does not trust with its key (one that does not protect its bucket) a random key rather than a memorable passphrase.
- Server-side: operator declares protected buckets (`--protected-bucket`); token compared in constant time (`hmac.compare_digest` Python).
- Matrix: protected bucket + missing/wrong token → `peers: []`, `error:"token_required"` (uniform — no bucket-existence oracle); correct token → full random `K` sample (default 20, `limit` 1..50). Open bucket: no token needed.
- **Private node** (`--private` / `HSYNC_RENDEZVOUS_PRIVATE=1`): the protected-bucket check applies to *every* bucket, not only the declared protected set. A bucket with no key loaded is refused exactly like a wrong token (same `token_required` answer, same failed-token budget), so the set of provisioned buckets is not observable either. `leave` is gated in this mode too — an anonymous `leave` would let anyone who knows a `(cid, bucket)` pair spoof a departure; `leave` has no response frame, so a refusal is a silent drop. Startup fails fast (exit code 2) when `--private` is set with zero group keys. The wire format is unchanged: this is a server-side policy.
- **Record ownership (open nodes)**: creating, replacing or renewing a `(cid, bucket, group)` record is honoured only from the source network the record was registered from — the observed source IP (the peer itself or its NAT umbrella) — or, on a protected/private bucket, with a valid token from any source. A `register`, `refresh` or `leave` from any other source is silently dropped: a peer that learns another peer's `(cid, bucket, group)` (e.g. from an anonymous `query`) cannot point that rendezvous record at different endpoints, keep a hijacked record alive through the victim's own refresh, or evict it. **Ownership follows liveness**: a record past its TTL is absent for every decision, so a source-IP change (or a node that went away) frees the key for re-registration at the TTL boundary, and a `refresh` never revives an expired record — the peer registers again. On protected/private buckets the token authenticates bucket membership (not a specific CID), so a token holder may replace a record from any source; the private/protected token path also removes every `(cid, bucket)` record on `leave`.
- **Refusal error domain**: a refusal is a `response` with `peers: []`, `count: 0` carrying exactly one of `token_required` (authorization — never reveals whether a bucket exists), `rate_limited` (per-IP or per-`(IP, bucket)` limit; `retry_after` is the seconds until that limiter refills) or `overloaded` (the node is at its host-derived capacity ceiling; `retry_after` is advisory backpressure, not a client abuse signal). An `error` value outside that set is invalid. Implementations must accept all three so a node's capacity answer is never misread as a contract violation.
- Rate limits (in-memory token buckets), every limiter keyed by source IP so one source cannot exhaust another's budget: `query` 150/min per `(IP, bucket)` (burst 160) plus an aggregate 300/min per IP across every bucket (burst 320, anti-enumeration); `register`/`refresh` 120/min per `(IP, bucket)` (burst 80); `relay_connect` 60/min (burst 40) and `relay_listen` 20/min (burst 10) per `(IP, bucket)`; failed-token attempts 60/min per IP. On limit: respond `{error:"rate_limited", retry_after:<s>}` — never silently drop. A silent malformed/unknown-frame budget (240/min per IP, burst 240) gates the parser: once an IP exhausts it, its frames are dropped before validation, so a parse flood costs no event-loop CPU. Every limiter's tracked-key population is capped from the host resources, so per-IP/bucket churn cannot grow it without bound.
- **Sizing rules** (what the budgets above are derived from, so they stay derivable rather than arbitrary):
  1. **One budget per request, one request per connection.** A client opens a connection per exchange, so the frame admission never exceeds the connection guard (`20 req/s ≤ 30 handshakes/s`, `burst 400 ≤ burst 400`); the transport is never the tighter of the two for a legitimate client.
  2. **A source may pin at most ~1 Mbit/s of egress.** A `query` is answered with up to 32 KiB (§Bounded response), so the aggregate query budget stays at 5/s.
  3. **A bucket may spend at most half of its source's aggregate budget**, so one group behind a NAT cannot starve the other groups behind the same address (`150 = 300 / 2`).
  4. **A burst covers a simultaneous start, a rate covers abuse.** The bursts are sized for a whole NAT umbrella (up to 40 clients, one register plus the client's start burst each) while the sustained rates stay the per-source anti-abuse ceiling.
  5. **A per-`(IP, bucket)` budget always admits the fastest cadence a client may configure** (one request per second), so a correctly configured client is never refused for polling at its own floor.
  6. **The sustained handshake rate is the per-source CPU bound.** It is what blunts a handshake flood (a firewall is not assumed); the burst absorbs the cold start, which is a spiky, non-sustained shape.
- A refusal is answered with `rate_limited` **and counted**: the node exposes aggregate, peer-free counters of refusals by reason, of rate-limit refusals by the budget that produced them and of silently dropped frames by reason (`hsync_rendezvous_refusals_total`, `hsync_rendezvous_limit_hits_total`, `hsync_rendezvous_drops_total`). That is how an operator distinguishes a limit clipping legitimate traffic from abuse.
- **Bounded state**: the routing table and the rate-limiter maps have host-derived ceilings (from available RAM and CPU count, with conservative floors). The routing table is bounded globally, per **source** (half a group, never below 64 records, so one address cannot fill a group while a home or a small office behind one NAT fits), per **bucket** and per `(bucket, group)`: `group` is registrant-chosen, so the per-bucket ceiling is the one that cannot be rotated around, and one bucket can never be filled to the global ceiling or dominate its random sample. A `register` that would exceed any ceiling is refused with `{error:"overloaded", retry_after:<s>}` after a reclamation sweep, never by growing RAM without limit. `overloaded` is **node capacity**, not a client rate limit: a requester should treat it as transient backpressure (retry, or prefer another rendezvous), and it must not be counted against the source as abuse. `retry_after` is advisory.
- **Bounded response**: a `response` relays at most four `endpoints` per peer and the relayed peers stay within a 32 KiB frame budget (the peer count is reduced when the budget is exhausted; `count` always reports what was actually relayed). A registrant controls its own endpoint data, so the sample size alone is not a bound on what one query makes the node emit.

## In-memory routing table

- Key `(cid, bucket, group)` → `{ip, port, proto, cert_fp, version, protocol, endpoints[], connected, reachable, capacity, expires_at}`.
- TTL 60 s; client refresh every 30 s; prune every 15 s; response = random `K` sample.
- Responses relay the peer's first four declared `endpoints[]` (empty for a peer that advertised none), within a 32 KiB frame budget.
- RAM-only, bounded globally, per bucket and per `(bucket, group)` by host-derived ceilings (no disk persistence, no unbounded growth).