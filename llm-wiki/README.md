# HSYNC Rendezvous — LLM Wiki (Index)

A map of `hsync-rendezvous` for agents: the no-log, zero-knowledge P2P rendezvous
node speaking `rdv/1` over QUIC/UDP and TLS/TCP. One wire contract
(`protocol-spec/rdv-1.md`), a Python implementation in `python/` (v1, complete)
and a C port in `c/` (not started; `c/README.md`).

**What this wiki is for.** Where things live, how the pieces interact, the
invariants the code relies on, and *why*. It does not restate what the code
says: defaults, flags, env vars, limits and step-by-step flow are read from the
referenced symbols; the protocol itself is read from the spec. When the wiki
and the code disagree, the code wins: fix the page.

**References.** `path/to/file.ext::Symbol` (methods `Class.method`), relative to
this repository root (`python/src/hsync_rendezvous/...`); cross-repo references
start with the sibling repo (`hsync-common/...`). They are code spans, not
links. `python3 ../hsync-common/scripts/dev/check_doc_links.py .` (from the
workspace root: `hsync-common/scripts/dev/check_doc_links.py hsync-rendezvous`)
fails on any reference or relative link that no longer resolves.

## Hard invariants (read before touching any module)

1. **No-log.** The process never writes peer data (IPs, CIDs, timestamps) to
   disk. The only on-disk artifact is the operator's own TLS identity
   (persistent by default, `--ephemeral` keeps it in memory). Diagnostics are
   stderr-only: an always-on peer-free channel and an opt-in peer-aware
   `--debug` one. Why: a rendezvous node sees who talks to whom; operators must
   be able to run it without becoming a metadata log. Ref:
   `python/src/hsync_rendezvous/core/diagnostics.py`, `python/tests/test_nolog.py`
   (read-only filesystem sandbox); the C port needs an equivalent test.
2. **RAM only, bounded.** Routing, limiter and relay state live in memory and
   are capped from the host's RAM/CPU, so adversarial churn gets backpressure,
   never unbounded growth; what a registrant controls never sizes what the node
   allocates or emits. Ref: `python/src/hsync_rendezvous/core/routing.py::RoutingTable`,
   `python/src/hsync_rendezvous/core/resources.py::ResourceLimits`,
   `python/src/hsync_rendezvous/core/limits.py`.
3. **Rigid schema.** Frames are strict `hsync-common` models (no coercion, unknown
   fields rejected, `null` only where nullable, field domains enforced). An
   invalid frame is silently dropped: no oracle, and never reinterpreted or
   partially applied. Ref: `hsync-common/hsync_common/protocol/rendezvous.py::RDV_FRAME_ADAPTER`.
4. **Contract ownership.** Frame models are imported from `hsync-common`, never
   re-declared; `fixtures/` and `protocol-spec/rdv-1.schema.json` are generated
   mirrors (never edited here); `protocol-spec/rdv-1.md` owns the semantics.
   Never fork the spec into `python/` or `c/`.
5. **Protected buckets.** The token is bound to the node identity, compared in
   constant time whether or not the bucket has a key, and refusals are uniform
   (`token_required`): no bucket-existence or provisioned-set oracle. The group
   key is the token's only entropy, so key sources enforce a minimum length.
   `--private` widens the same policy to every bucket (incl. `leave`). Ref:
   `python/src/hsync_rendezvous/core/handler_policy.py::AuthorizationPolicy`,
   `hsync-common/hsync_common/protocol/rdv_tokens.py::derive_bucket_token`.
6. **Record ownership.** `register`/`refresh`/`leave` are honoured only from the
   record's observed source IP (or with a valid token on a gated bucket), so a
   learned `(cid, bucket, group)` cannot be hijacked, kept alive or evicted by
   a stranger. Ownership follows liveness (`RoutingTable.get` is active-only).
   Ref: `python/src/hsync_rendezvous/core/handler.py::RendezvousHandler._may_replace`.
7. **Per-source budgets** key on the IPv4 address or IPv6 /64
   (`python/src/hsync_rendezvous/core/source.py::source_key`); ownership keeps the
   exact address. Every limiter is per source, never a shared per-bucket budget.
8. **Zero backward compatibility.** Breaking the wire contract bumps the
   mandatory `protocol_version` and updates models, mirrors, spec, every
   implementation and tests atomically; no shims, no one-language-only behavior.
9. **Python/C parity.** Whatever the Python node does on the wire and CLI
   (exit codes, error keywords, flags) is the contract the C port must
   reproduce; the language-neutral suite `tests/` proves it. Do not add packaging
   logic inside a per-language script.

## Map

| Page | Read it when working on | Code |
| --- | --- | --- |
| [architecture.md](architecture.md) | anything: layers, request pipeline, security model, packaging, tests | `python/src/hsync_rendezvous/`, `packaging/`, `compile.sh` |
| [data-models.md](data-models.md) | frame models, record/runtime structures, advisory fields | `hsync-common/hsync_common/protocol/rendezvous.py`, `python/src/hsync_rendezvous/core/routing.py` |
| [decisions.md](decisions.md) | why something is the way it is (numbering is stable; reference by `#n`) | everywhere |

Human docs: `docs/` (operator/user guides); `protocol-spec/rdv-1.md` (wire SSOT);
`hsync-common/docs/p2p-protocol.md` (read before touching rendezvous rules).

## Quick facts

- One process, one routing table, listeners on both transports and one or more
  ports (`--listen-ports`); one persistent identity shared by both.
- Cross-repo: `hsync-common` owns models, tokens, rate limiter, TLS and UPnP
  helpers; `hsync-client` is the main consumer; `hsync-desktop` and
  `hsync-wd-os5` use it through the client; Android does not speak `rdv/1`
  (LAN-only discovery).
- A change to CLI flags, `HSYNC_RENDEZVOUS_*` variables or defaults also updates
  the man page, the `.deb`/service units, `README.md`, `docs/usage.md` and the
  black-box suite (see `AGENTS.md`).
- Benchmarks (`bench/`) are only relevant when measuring performance.
