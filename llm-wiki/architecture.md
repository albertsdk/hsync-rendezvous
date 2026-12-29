# Architecture — hsync-rendezvous

Two interchangeable listeners on the same ports — QUIC/UDP (aioquic) and
TLS/TCP (asyncio + ssl), TLS 1.3 on both — in front of one transport-agnostic
request handler with RAM-only state. The wire contract is
`protocol-spec/rdv-1.md`; this page maps it to code. Package layout rule:
`protocol/` (contract + framing) → `core/` (state, policy, handler, relay) →
`transport/` (QUIC/TCP/TLS/STUN) → root orchestrators; `__init__.py` files are
empty on purpose (#89).

## Map

All paths under `python/src/hsync_rendezvous/`.

| Area | Entry points | Role |
| --- | --- | --- |
| Process | `main.py::main`, `cli.py::run`, `cli.py::_async_main` | `--version` answered before importing the CLI stack; Typer app; startup config, listener binding, background duties, graceful teardown |
| Assembly | `server.py::start_servers`, `server.py::start_tcp_servers` | Binds handler, identity and guard to every `(port, transport)`, best-effort per pair; re-exports the transport surface |
| QUIC | `transport/quic.py::RendezvousQuicProtocol`, `RendezvousQuicServer`, `transport/quic_flow.py::QuicStream` | RETRY, admission, bounded streams, one session per bidi stream, relay stream classification on the first frame |
| TCP | `transport/tcp.py::RendezvousTcpProtocol` | Admission before the handshake; one connection = one session |
| TLS / identity | `transport/tls.py::build_tls_context`, `core/identity.py::load_or_create_identity` | ECDSA P-256 identity, ALPN `hsync-rdv/1`; key loaded without touching a filesystem path where possible |
| STUN | `transport/stun.py::StunResponder` | Endpoint discovery on the QUIC socket, ahead of aioquic |
| Session | `transport/session.py::serve_rdv_session` | Transport-agnostic NDJSON request loop + relay hand-off; framing in `protocol/framing.py::read_ndjson` |
| Handler | `core/handler.py::RendezvousHandler.handle` | Request state machine; reply bytes from `core/wire.py` |
| Policies | `core/handler_policy.py::AuthorizationPolicy`, `RequestRateLimits` | Token gating; every per-source budget and its sizing rules |
| State | `core/routing.py::RoutingTable`, `core/resources.py::ResourceLimits`, `hsync-common/hsync_common/net.py::source_budget_key` | Bounded routing table; host-derived ceilings; accounting key |
| Guard | `core/guard.py::ConnectionGuard` | Per-IP handshake budget and connection caps, charged before any handshake work |
| Relay | `core/relay.py::RelayRegistry`, `core/relay_shaper.py::RelayShaper`, `protocol/relay_wire.py` | Opaque byte relay between two peers; byte-rate shaping |
| Observability | `core/stats.py::NodeStats`, `metrics.py::MetricsServer`, `core/diagnostics.py`, `lifecycle.py` | Peer-free aggregates; loopback `/metrics`; two stderr channels; supervised periodic duties |
| Secrets | `secret_sources.py::load_keys`, `read_metrics_token` | Group keys / metrics token read once at startup |
| Service | `systemd.py`, `binding.py`, `upnp.py::UpnpManager` | sd_notify; bind errors and exit codes; optional UPnP mapping |
| Fuzz | `python/fuzz/fuzz_boot.py`, `python/fuzz/fuzz_guided.py` | Deterministic and coverage-guided fuzzers with security-invariant oracles |

Frame models: `hsync-common/hsync_common/protocol/rendezvous.py`, see
[data-models.md](data-models.md). Limiter, token derivation, UPnP, runtime/cgroup
and TLS helpers are `hsync-common` SSOTs shared with the client.

## Request pipeline (`RendezvousHandler.handle`)

Order matters; each step exists for a reason:

1. **STUN first** on the QUIC socket: a binding request is answered and consumed
   before aioquic sees it (aioquic routes by connection id; a STUN request has none).
2. **Frame bounds**: one newline-terminated frame, size-bounded (oversize closes
   the stream), per-frame and per-session absolute deadlines so a trickle cannot
   pin a session; the relay hand-off runs outside the session deadline.
3. **Malformed-frame gate** before parsing: an IP that exhausted its invalid-frame
   budget is dropped before `validate_json`, so a parse flood costs no CPU.
4. **Single-pass validation**; failure → silent drop, charging only the
   malformed budget, never the valid-frame admission (a garbage sender must not
   throttle valid NAT neighbours). Only a *valid* frame charges per-IP admission.
5. **Per-type limits**, all keyed by source (see invariants in the README).
6. **Authorize** (gated buckets): constant-time, same work whether or not the bucket
   has a key; failures drain a failed-token budget; uniform `token_required` / `rate_limited`.
7. **Ownership check, then mutation**. Capacity refusals use `overloaded`
   (node capacity), distinct from `rate_limited` (source abuse) and `token_required` (#55).
8. **Reply** as already-serialized bytes written verbatim.

## Invariants & gotchas

### Security and abuse bounds
- **RETRY + `ConnectionGuard`** before any connection state: RETRY stops spoofed
  amplification, the guard stops real-IP handshake floods the node would otherwise
  pay CPU/memory for; `RendezvousQuicServer` admits an Initial before a
  `QuicConnection` exists and drops a refused one in silence; deployable bare, no
  firewall assumed (#43). The guard shares
  the `--no-rate-limit` seam (CLI-only, never a production option, #14).
- **TCP admission before TLS**: `connection_made` charges the guard, pauses reading,
  then `loop.start_tls` — `start_server(ssl=...)` would race the already-buffered
  ClientHello. ALPN is enforced server-side (Python does not abort on no overlap) (#78).
- **Relay-attach exemption**: a TCP `relay_attach` is exempted from the handshake
  budget only once `RelayRegistry._attach` matched it to a pending session
  (each attach is a new TCP connection); QUIC is never exempted (#78).
- **Relay** is opaque (no TLS termination; peers' pins stay the identity proof),
  served to token-gated buckets unless opened, quota-bounded (`--no-relay` =
  discovery-only), and listener-keyed by `(cid, bucket, group)` so a stranger
  cannot take over a listener (#75, #92).
- **QUIC memory** is bounded by the node's own streams (`transport/quic_flow.py`):
  aioquic's asyncio streams grant credit on arrival and never pause a writer
  (#94).
- **STUN** is strict and per-source rate-limited: it is an unauthenticated
  amplification surface (#83).
- **Frame-domain tightness** (`BucketToken`, `CONNECTED_MAX`, dialable hosts, full
  SHA-256 `cert_fp`) turns values outside the derivation/accounting domain into
  invalid frames rather than storage/relay events (#46).
- **Group keys** enter only by fd or a regular file, read once, size/time bounded,
  fd 1/2 and symlinks refused, duplicate buckets are errors (#46, #54, #59, #61).
  A protected bucket declared without a key, or `--private` without any key, fails
  fast with `RendezvousConfigError` (exit 2).
- **Identity**: written atomically via a unique temp; loaded only if key matches
  cert; rotation preserves SANs, is explicit and never hot (restart required, the
  node has no reload path) (#54, #62, #66). Packaged units must pin `--identity`
  under `StateDirectory` (a `DynamicUser` has no home) (#58). A root-run
  `identity rotate` writes as root, then chowns the file to the owner of its
  directory (a `DynamicUser` state dir sits under the 0700 `/var/lib/private`,
  which the service uid cannot traverse from outside its namespace)
  (`privileges.py::give_to_directory_owner`).

### Lifecycle and observability
- **Exit codes**: 2 configuration, 3 listener bind failure, 4 unwritable ready file;
  message keywords are part of the CLI contract (C port must reproduce them) (#27, #36).
- **Readiness** (`--ready-file`, sd_notify `READY=1`) is signalled together after
  the listeners (and metrics endpoint) are bound; binding is best-effort per
  `(port, transport)`, the node fails only if nothing binds (#57, #68).
- **Signals**: SIGINT/SIGTERM graceful (SIGINT handled explicitly), SIGHUP ignored;
  a dead stderr retires the diagnostics sink instead of raising (#63, #67).
- **Duties are supervised** (`lifecycle.py::restart_loop`): a silently dead prune
  or watchdog loop is worse than a noisy one (#86).
- **Two diagnostics channels**: always-on `warn`/`error` accept only an allow-list
  of non-identifying fields (a peer key raises); `--debug` is the full peer-aware
  log, stderr only (#25, #36).
- **Metrics** are peer-free, closed label sets, updated at the event (peaks cannot
  be sampled); `/metrics` is loopback-only, bearer-token mandatory, stdlib only
  (#71, #72, #79). Reference for numbers: `docs/metrics.md`.
- **UPnP** is best-effort and stateless without an IGD; SSDP replies and
  `LOCATION`s are SSRF-hardened in `hsync-common`; the mapping has a finite lease
  and is removed on graceful stop (#42, #64).

### Packaging and build
- `compile.sh` (root) only dispatches and assembles; `python/compile.sh` builds
  binaries only. A new language plugs into `validate_language`, `_build_native`,
  `_build_onedir`, `_container_native_cmd`, `_container_build_cmd` (#7).
- Native/`deb` builds embed the host's glibc; portable artifacts are the
  container-built `deb-all`/`rpi`/`rpm-all` ones (#37, #60). Container builds need
  explicit `/build` and `/out` mounts and `--only main,build` (#38, #39).
- Units: `Type=notify` + watchdog, restart/resource bounds; a package upgrade
  stops/starts but never changes the administrator's enablement (#68–#70). The
  group-keys credential source must always exist (#53).
- Distribution entry points (installer, Docker/Compose, `.deb`, `.rpm`, `run.sh`,
  PyPI) share a shape with `hsync-server`; `install.sh` verifies the image
  signature before writing anything (#41, #56, #74, #85).

## Tests

| Suite | Scope |
| --- | --- |
| `python/tests/` | White-box unit suite per module (`test_nolog.py` enforces no-log) |
| `tests/` (root) | Language-neutral black-box suite: spawns `HSYNC_RENDEZVOUS_BIN`, speaks only `rdv/1` + the CLI, gated by `HSYNC_BB_RENDEZVOUS=1`; must never import `hsync_rendezvous`; readiness keys on the ready file appearing with a PID, not PID equality (onefile binaries run in a child) (#13, #15). `tests/test_bb_rendezvous_conformance.py` replays `fixtures/` |
| `python/tests/test_fuzz_harness.py` | Bounded fuzz bursts; oracles check security invariants (e.g. no cross-record leak), not just crash-freedom (#47, #48) |
| `bench/` | L2/L3 are language-neutral; L1/L4/L5 Python-internal. Only when measuring performance |

## Cross-repo and parity

- `hsync-client` consumes the same models and derives tokens with
  `hsync-client/hsync_client/p2p/rendezvous/rdv_client.py::RendezvousClient.bucket_token`;
  redundancy across nodes is client-side (a node never re-publishes another's
  records, #77).
- Android does not speak `rdv/1` (LAN-only discovery).
- The C port (`c/`, not started) must pass the same `tests/` and fixtures, reject
  unknown fields explicitly, ship a no-log enforcement test and libFuzzer targets.

## See also
[data-models.md](data-models.md), [decisions.md](decisions.md),
`protocol-spec/rdv-1.md`, `hsync-common/docs/p2p-protocol.md`, `docs/`.
