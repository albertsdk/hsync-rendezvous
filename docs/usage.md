# Usage reference — hsync-rendezvous

Reference for the CLI, the environment variables, the group-keys contract and
the OS service units. Installation and the open-mode quick start are on the
[welcome page](README.md).

## Command

```text
hsync-rendezvous run [OPTIONS]
hsync-rendezvous identity show [--identity PATH] [--pem]
hsync-rendezvous identity rotate [--identity PATH] [--public-host NAME]...
hsync-rendezvous --version
```

### `run` options

Most options also have an environment form, listed in
[Environment variables](#environment-variables); the listen options, `--upnp`,
`--ttl`, `--public-host` and `--no-rate-limit` are flag-only. A flag wins over
its variable.

| Option | Default | Description |
|---|---|---|
| `--listen-host` | `0.0.0.0` | Address to bind, with an optional port (`HOST[:PORT]`, e.g. `0.0.0.0:443` or `[::1]:443`). Applies to both transports (QUIC/UDP and TLS/TCP). |
| `--listen-port` | `443` | Port (1–65535) for both listeners. Ports below 1024 need root or `CAP_NET_BIND_SERVICE` (the systemd unit grants it). Mutually exclusive with a port in `--listen-host`. |
| `--listen-ports` | *(none)* | Comma-separated ports served by **one process** on both transports, sharing one routing table. Use it when a client's egress firewall blocks UDP 443 but allows another port. Recommended set: `443,53` (53 is usually held by the local resolver: free it or omit it). Binding is best-effort per (port, transport): a port that cannot bind is skipped with a warning, and the node fails only if **no** transport binds any port. Mutually exclusive with `--listen-port` and a port in `--listen-host`. |
| `--udp` / `--no-udp` | enabled | Serve the **QUIC/UDP** listener. |
| `--tcp` / `--no-tcp` | enabled | Serve the **TLS/TCP** listener on the same ports. Clients pick a transport with `--rendezvous-transport`; both work for discovery and relay. Use `--no-tcp` when a co-hosted HTTPS server holds TCP 443. Disabling both transports is a configuration error (exit code 2). |
| `--stun` / `--no-stun` | enabled | Answer STUN (RFC 5389) binding requests on the QUIC/UDP port, so a peer can learn the public address of the socket it will hole-punch from. Answers reveal only the requester's own endpoint and are rate-bounded per source. |
| `--identity` | XDG state path | Path of the persistent TLS identity (key+cert), created on first run and reused, so the fingerprint stays stable and clients can pin it. Default: `$HSYNC_RENDEZVOUS_IDENTITY`, else `$HSYNC_STATE_DIR/rendezvous/identity.pem`, else `$XDG_STATE_HOME/hsync/rendezvous/identity.pem` (`~/.local/state/…`). |
| `--ephemeral` | off | Keep the identity in memory and write no file (read-only filesystems, throwaway nodes). The fingerprint changes on every restart, so clients cannot pin it. Mutually exclusive with `--identity`. |
| `--public-host` | *(none)* | Public hostname or IP to add to the certificate SAN (repeatable). |
| `--protected-bucket` | *(none)* | Bucket that requires a valid `bucket_token`; repeat once per bucket (`--protected-bucket shared --protected-bucket home`). Each declared bucket must have its key provisioned, or startup fails (exit code 2); the keys file may carry extra buckets. Undeclared buckets stay open unless `--private` is set. The variable takes the buckets comma- or space-separated. |
| `--keys-fd` | *(none)* | File descriptor carrying the group keys (see [Group keys](#group-keys---keys-fd----keys-file)). |
| `--keys-file` | *(none)* | File carrying the group keys, read once at startup and never written. The portable alternative to `--keys-fd` for service managers that cannot pass a descriptor (Windows/WinSW); the two are mutually exclusive. A missing or non-regular file, or a symlink, is a configuration error (exit code 2). |
| `--private` | off | Private node: every frame needs a valid `bucket_token` for **every** bucket. Starting without a group key fails (exit code 2). See [Private node](#private-node-authenticated-rendezvous). |
| `--upnp` | off | Map every bound port with UPnP, for each enabled transport (UDP for QUIC, TCP for TLS/TCP). With `--listen-ports`, every bound port is mapped. |
| `--relay` / `--no-relay` | enabled | Relay the peers' opaque bytes, so two peers that no inbound NAT mapping reaches can still sync through this node. With `--no-relay` the node answers `relay_listen`/`relay_connect` with `relay_unavailable` and only directly reachable peers connect. Relaying spends your uplink, which is why the limits below stay in force. |
| `--relay-open-buckets` / `--no-relay-open-buckets` | disabled | Also relay open (token-free) buckets, for anyone who can reach the node. By default only token-gated buckets are relayed. |
| `--relay-idle-timeout` | `120` | Seconds without traffic before a relayed session (or a listener control stream) is closed. Range `30..3600`. |
| `--relay-session-bytes` | `4294967296` (4 GiB) | Close a relayed session after this many forwarded bytes (`0` = no cap); the client pairs again. |
| `--relay-session-seconds` | `3600` | Close a relayed session after this long (`0` = no cap); the client pairs again. |
| `--relay-bandwidth` | `8192` | Aggregate relay throughput cap in KiB/s (`0` = unlimited), shared equally among the sources relaying. Excess traffic is throttled, never dropped. |
| `--ttl` | `60` | Record TTL in seconds (1–3600). Keep it **above** the clients' refresh interval (`HSYNC_RENDEZVOUS_SERVER_REFRESH_INTERVAL`, 30 s by default), or live records expire between two refreshes. |
| `--debug` | off | Emit the full operation log to stderr, **including peer identity** (see [Diagnostics](#diagnostics)). |
| `--ready-file` | *(none)* | Write the process PID to this path once a listener is bound. An unwritable path fails with exit code 4. |
| `--metrics-host` | `127.0.0.1` | Address of the `/metrics` endpoint. Only a loopback address (`127.0.0.1`, `::1`) or `localhost` is accepted: the endpoint serves plain HTTP. |
| `--metrics-port` | *(disabled)* | Serve aggregate metrics on `--metrics-host:PORT`. Requires a bearer token; see [Metrics](#metrics). |
| `--metrics-token-fd` | *(none)* | File descriptor carrying the metrics bearer token (one line, at least 32 characters). Preferred on POSIX service managers. |
| `--metrics-token-file` | *(none)* | File carrying the bearer token; the portable alternative to `--metrics-token-fd` (mutually exclusive). |
| `--stats-file` | *(none)* | Write the aggregate counters to this path in Prometheus text format (node_exporter textfile collector), replaced atomically every `--stats-interval`. |
| `--stats-interval` | `15` | Seconds (1–3600) between two publications, to `STATUS=` on the service manager and to `--stats-file`. |
| `--no-rate-limit` | off | Disables rate limiting. A test and benchmark seam: **never enable it in production**. It is CLI-only on purpose, so a stale `.env` or unit setting cannot unthrottle a node. The `hsync_rendezvous_connections_*` gauges stay at 0 in this mode. |

### `identity show`

Prints the persisted identity fingerprint, or the public certificate with
`--pem`. `--identity PATH` is optional and defaults to the standard state path.
The private key is never printed.

```bash
hsync-rendezvous identity show
# → sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef
```

### `identity rotate`

Regenerates the persisted key+cert and prints the new fingerprint, which you
distribute to clients. `--identity PATH` is optional; a service that uses an
explicit `--identity` must repeat it here.

- Existing DNS/IP SANs are kept; pass `--public-host` only for new names.
- Run as root, it hands the new file to the owner of the identity's directory,
  so the service account keeps read access.
- **Restart the node** afterwards: the identity is loaded at startup. Then check
  what clients actually see with
  `hsync trust rendezvous-server fingerprint <host:port>` (`identity show`
  prints the file, not the served certificate).
- Give clients both the old and the new fingerprint during the rotation
  window (`--rendezvous-server-fingerprint` is repeatable): after the restart
  the node serves only the new certificate.
- Rotation also repairs an identity whose key no longer matches its
  certificate. A file that is not a valid PEM identity is refused: delete it and
  restart to regenerate.

```bash
hsync-rendezvous identity rotate --identity /var/lib/hsync-rendezvous/identity.pem \
    --public-host rdv.example.com
```

The full procedure is in [operations.md](operations.md#rotate-the-identity).

### `--version`

Prints the version and the protocol, e.g.
`hsync-rendezvous 1.0.0 (rdv/1, Python v1)`, then exits.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Normal termination (Ctrl+C / SIGTERM). |
| 2 | Configuration error: missing group key, duplicate `bucket=` line, `--private` without a key, `--keys-fd` together with `--keys-file`, out-of-range `--ttl`, etc. The node refuses to start. |
| 3 | Listener bind failure (transport listeners or `/metrics`): port privileged or in use, or `--listen-host` is not a local address. The stderr message says how to fix it. |
| 4 | Readiness-file failure: `--ready-file` points at a path the node cannot create (missing directory, no permission, or an existing file, even a stale one). |

## Environment variables

| Variable | Meaning |
|---|---|
| `HSYNC_RENDEZVOUS_KEYS_FD` | Same as `--keys-fd`; what service wrappers set. |
| `HSYNC_RENDEZVOUS_KEYS_FILE` | Same as `--keys-file`. |
| `HSYNC_RENDEZVOUS_PROTECTED_BUCKETS` | Same as `--protected-bucket`; buckets comma- or space-separated (`shared,home`), empty = open. |
| `HSYNC_RENDEZVOUS_IDENTITY` | Same as `--identity`; overrides the default state path. |
| `HSYNC_STATE_DIR` | Installation state directory; the default identity lives under its `rendezvous/` subdirectory. |
| `HSYNC_RENDEZVOUS_EPHEMERAL` | Same as `--ephemeral`; `1` keeps the identity in memory. |
| `HSYNC_RENDEZVOUS_PRIVATE` | Same as `--private`; `1`/`true` enables, `0`/`false` disables. To turn private mode off in a drop-in, set it to `0`: commenting the line is not enough if the unit or another drop-in sets it. Needs at least one `bucket=<hex-key>` line (otherwise exit code 2). |
| `HSYNC_RENDEZVOUS_RELAY` | Same as `--relay`; `0` disables the relay (discovery only), `1` forces it on. |
| `HSYNC_RENDEZVOUS_RELAY_OPEN_BUCKETS` | Same as `--relay-open-buckets`. |
| `HSYNC_RENDEZVOUS_RELAY_IDLE_TIMEOUT` | Same as `--relay-idle-timeout`. |
| `HSYNC_RENDEZVOUS_RELAY_SESSION_BYTES` | Same as `--relay-session-bytes`. |
| `HSYNC_RENDEZVOUS_RELAY_SESSION_SECONDS` | Same as `--relay-session-seconds`. |
| `HSYNC_RENDEZVOUS_RELAY_BANDWIDTH` | Same as `--relay-bandwidth`. |
| `HSYNC_RENDEZVOUS_UDP` | Same as `--udp`; `0` disables, `1` forces on (default: on). |
| `HSYNC_RENDEZVOUS_TCP` | Same as `--tcp`; `0` disables, `1` forces on (default: on). |
| `HSYNC_RENDEZVOUS_STUN` | Same as `--stun`; `0` disables, `1` forces on (default: on). |
| `HSYNC_RENDEZVOUS_DEBUG` | Same as `--debug`; `1` enables the full operation log. |
| `HSYNC_RENDEZVOUS_READY_FILE` | Same as `--ready-file`. |
| `HSYNC_RENDEZVOUS_METRICS_HOST` | Same as `--metrics-host`. |
| `HSYNC_RENDEZVOUS_METRICS_PORT` | Same as `--metrics-port`. |
| `HSYNC_RENDEZVOUS_METRICS_TOKEN_FD` | Same as `--metrics-token-fd`. |
| `HSYNC_RENDEZVOUS_METRICS_TOKEN_FILE` | Same as `--metrics-token-file`. |
| `HSYNC_RENDEZVOUS_STATS_FILE` | Same as `--stats-file`. |
| `HSYNC_RENDEZVOUS_STATS_INTERVAL` | Same as `--stats-interval`. |

## Group keys (`--keys-fd` / `--keys-file`)

Group keys provision **protected buckets**. They are read once at startup from
either a **file descriptor** (`--keys-fd`, preferred on POSIX service managers)
or a **file** (`--keys-file`, the portable form for Windows/WinSW and simple
setups). The node never writes key material to disk. The two options are
mutually exclusive.

- `--keys-fd`: descriptors 1 and 2 are refused, the payload is capped at 1 MiB,
  and on POSIX the read times out after about five seconds, so a misrouted
  descriptor fails fast with a configuration error.
- `--keys-file`: the path must be a regular file (a symlink is refused). On
  POSIX, a group-writable or world-accessible file triggers a warning (0640
  group-read is accepted only when the group is dedicated to the service). You
  may delete the file after startup, but a restart needs it again.

Line format (comments and blank lines are ignored):

```text
# bucket=<hex-group-key>
shared=9f1c...
home=44ab...
```

A bucket may appear only once: a duplicate line is a configuration error.
Provisioning a key does not gate a bucket by itself: a bucket needs a token only
when declared with `--protected-bucket`, or when the node runs with `--private`
(which gates every bucket).

With a systemd credential (fd 5):

```bash
hsync-rendezvous run --protected-bucket shared --keys-fd 5 \
    5< /etc/hsync-rendezvous/group-keys
```

With the portable file form (used by the Windows service):

```bash
hsync-rendezvous run --protected-bucket shared \
    --keys-file /etc/hsync-rendezvous/group-keys
```

In a service unit, the bucket list comes from the environment:

```bash
HSYNC_RENDEZVOUS_PROTECTED_BUCKETS=shared,home hsync-rendezvous run \
    --keys-fd 5 5< /etc/hsync-rendezvous/group-keys
```

How it works for clients:

- Clients never send the group key. They send a `bucket_token` derived from it
  and from this node's certificate fingerprint, only when the node asks, so a
  token is valid on this node only. The derivation is in
  [the protocol specification](../protocol-spec/rdv-1.md) (section "Auth").
- A wrong or missing token gets a uniform `token_required`, and repeated
  failures get `rate_limited` with `retry_after`. The node never reveals
  whether a bucket exists.

## Private node (authenticated rendezvous)

An **open** node serves every bucket and gates only those declared with
`--protected-bucket`. A **private** node gates *all* of them: the mode for a node
that serves one community instead of the public.

```bash
# every bucket needs a key; without any key the node refuses to start (exit 2)
hsync-rendezvous run --private \
    --keys-fd 5 5< /etc/hsync-rendezvous/group-keys
```

What `--private` changes:

| Aspect | Open node (default) | Private node |
|---|---|---|
| `register` / `refresh` / `query` | token required only for `--protected-bucket`; records are owned by their source network | token required for **every** bucket |
| `leave` | honoured only from the network the peer registered from (a protected bucket also accepts a valid token from anywhere) | token required (an anonymous `leave` is silently dropped) |
| Bucket with no key loaded | served (public) | refused like a wrong token |
| Startup with no group key | allowed | fails, exit code 2 |
| Rate limits | unchanged | unchanged |

Notes:

- If you provision a key for every bucket, `--private` is the one-switch
  equivalent of declaring each with `--protected-bucket`, plus `leave` is gated
  and an **empty** key file is refused at startup (exit code 2) instead of
  leaving the node open.
- Clients need only the group key: no new protocol version, no client-side mode
  switch.
- Refusals stay uniform (`token_required`, then `rate_limited`), so a client
  cannot tell which buckets exist.
- To enable it in a service, uncomment the `HSYNC_RENDEZVOUS_PRIVATE=1` example
  in the unit or service XML shipped for your OS (see
  [Deploying as a service](#deploying-as-a-service)). On Windows, the keys file
  is passed with `--keys-file` (the installer creates it empty and grants
  LocalService read access).

### Provisioning and key rotation

1. Mint one group key per bucket, for example `openssl rand -hex 32`. It must be
   at least 32 characters (shorter is a configuration error, exit code 2). A
   client may instead use `HSYNC_P2P_PASSPHRASE` (at least 12 characters), which
   it derives to the same 64-hex key. For GUI clients (HSYNC Desktop), work the
   other way round: pick the shared password the devices use, derive the key with
   the client's `hsync derive-group-key --bucket NAME` (the key is specific to the
   bucket), and store that 64-hex output as the `bucket=<key>` line. Desktop always treats what a user types as a shared
   password, so a randomly minted key matches only raw-key CLI clients.
2. Write one `bucket=<key>` line per bucket to
   `/etc/hsync-rendezvous/group-keys` (0640, root-owned) and pass it with
   `--keys-fd` (packaged units: fd 5 in systemd, fd 3 in launchd) or
   `--keys-file /etc/hsync-rendezvous/group-keys` (Windows and simple setups).
   An **empty** file means no protected buckets (open mode); service installs
   ship it empty, so the node starts open until you provision keys.
   `--private` with an empty file is a configuration error (exit code 2).
3. Give the same key to the clients allowed in that bucket. Nothing else needs
   distributing: clients already pin this node's certificate.

**Revocation is key rotation**: there is no per-peer account to disable.
Replace the key in the group-keys file, restart the node and redistribute the
key; old tokens stop matching immediately. Treat a leaked group key as a leaked
node capability.

Trade-offs (by design):

- The token proves a *capability*, not an identity: on a protected or private
  bucket, whoever holds the key can register under any `cid` (or remove a known
  pair). Peers verify the TLS fingerprint of the peers they contact, so a
  spoofed entry does not survive contact.
- Rate limits still apply to legitimate key holders.
- There is no account system and no persistence: routing table, keys and limits
  live in RAM only (see [Privacy and anonymity model](#privacy-and-anonymity-model)).

## Endpoint candidates (`endpoints`)

`register` carries the peer's data-plane endpoint candidates. The node relays
the **first four, in order**, on every peer of a `query` response (an empty list
if the peer advertised none); the whole response stays within 32 KiB.

Each advertised `host` must be an IPv4/IPv6 literal or a DNS name; any other
value makes the frame invalid.

The list is advisory: the node never interprets or orders it. A requester
prefers a candidate reachable from its own network (a LAN address) over the NATed
public one, so two peers behind the same NAT still connect locally. The data
plane authenticates the peer by certificate pinning before any file is
exchanged.

## Peer capacity hint (`capacity`)

`register` may carry an advisory `capacity` hint (integer `0..32`, default `0`,
meaning "not a peer-download seeder"). The node echoes it in every peer of a
`query` response, so a client can pre-size its download concurrency.

It is unauthenticated and never a guarantee: the authoritative limit is the
`serve_slots` a peer advertises on the authenticated data-plane handshake. The
node never orders its random sample by `capacity`, so a self-declared value buys
no priority. `refresh` does not carry or change it.

## Election advertisement (`server_ready`, `prefer_master`, `never_master`)

A `register` may carry the master-election advertisement: `server_ready`,
`prefer_master`, `never_master`, `inbound`, `epoch` and `sync_direction`
(defaults: `false`, `false`, `false`, `false`, `0`, `bidirectional`). The node
echoes them on every peer of a `query` response, so devices that find each other
through the node run the same election they would run on a local network:

- `server_ready` marks the device currently serving the bucket: it wins over a
  newcomer, even one set with `prefer_master`, so a late joiner does not trigger
  a takeover.
- `never_master` excludes a device from candidacy (`hsync p2p --never-master`).
- `inbound` outranks a relay-only device, and `sync_direction` expresses the
  bidirectional preference.
- `epoch` is the leadership term, bumped when the device starts serving
  (`0` = never served). Between two serving devices the higher term keeps the
  role.
- No field is a timestamp, so a skewed clock cannot win mastership.

The node never interprets the advertisement, and the data plane still pins every
peer's certificate. A change is published with a new `register`; `refresh`
never alters it.

A device with a group key also signs its advertisement with `adv_mac`, which the
node cannot compute or verify: it only checks the format and relays it. Devices
sharing the key honour an advertisement only when its `adv_mac` verifies, so a
stranger on an open bucket can be listed but never become master. Devices
without a group key cannot tell a forged advertisement from a real one:
configure a group key on every device that uses a public node.

## Privacy and anonymity model

A rendezvous turns a group of devices into a **private P2P network over the
Internet**: they find each other through the node, while file data flows only
between peers. These are the properties you and your community can rely on.

- **No accounts** — no user database and no per-peer credential. The only
  credential is the group key of a protected bucket or private node: a
  *capability*, not an identity.
- **Pseudonymous, not anonymous** — the `cid` a client presents in p2p mode is
  its persistent device identifier (the `device_id` that anchors TOFU pins): a
  stable pseudonym.
- **Nothing survives the process** — peer data (IPs, CIDs, timestamps), the
  routing table, the group keys and the rate-limit windows live only in RAM;
  records expire after `--ttl` (default 60 s, max 3600 s). Stop the process and
  every trace of the network is gone.
- **No peer data on disk** — the only persistent artifact is the node's own
  self-signed key+cert (ECDSA P-256, `0600` in a `0700` directory), kept so the
  fingerprint is stable; `--ephemeral` drops even that. With `--ready-file`, a
  PID file is also written and removed on graceful shutdown.
- **Uniform refusals** — a wrong or missing token and a bucket with no key loaded
  get the same `token_required` (then `rate_limited` with `retry_after`), so a
  client cannot tell which buckets exist or that a private node gates
  everything.
- **Records are owned by their source** — creating, replacing or renewing a
  record is honoured only from the source address that registered it (or with a
  valid token on a protected bucket). A peer that learns another's
  `(cid, bucket, group)` cannot redirect, keep alive or evict its record.
- **Silent about peers by default** — the always-on log (stderr: the system log
  under the shipped units) carries only the node's own state and can never
  contain a CID, bucket or IP. `--debug` is the only channel that can, and it is
  opt-in (see [Diagnostics](#diagnostics)).

### Transport security

- **Two interchangeable transports**, **QUIC/UDP** and **TLS/TCP**, on the same
  ports (default 443), both with TLS 1.3, ALPN `hsync-rdv/1`, the same identity
  and the same frames. A passive observer cannot read the peer list on either.
- **Self-signed certificate**, authenticated by SHA-256 fingerprint: on a
  terminal the first contact is confirmed at a prompt (the default `ask` policy,
  like `ssh`), while an unattended client pins the fingerprint or trusts the
  first sighting (see [TLS identity & pinning](#tls-identity--pinning)). One
  identity serves both transports.
- **Connection guard**: QUIC `RETRY` address validation, a per-source budget of
  new connections and handshakes, and per-IP and process-wide caps on open
  connections, all sized from the host's RAM and CPU and enforced before any
  connection state or handshake work exists (on TLS/TCP, before any byte is
  read). Flood throttling needs
  no external firewall; a distributed volumetric attack still needs upstream
  mitigation. An IPv6 source counts as its whole /64, so rotating addresses
  inside it gains nothing.
- **Bounded sessions**: a request frame must arrive within a few seconds of its
  first byte and the request phase has an absolute lifetime, so a trickling peer
  cannot hold a connection open. Relay sessions keep their own idle timeout,
  byte, duration and bandwidth limits. Unread and unsent bytes are bounded per
  stream and per connection, so a slow relay receiver holds the sender back.
- **Layered in-memory rate limits**, keyed by source address: per-IP admission
  over every valid frame, per-`(IP, bucket)` windows for `register`/`refresh`,
  `query` and relay frames, an aggregate per-IP `query` cap, the failed-token
  budget, and a pre-parse budget for malformed frames. They are sized so a whole
  home or office behind one address is never refused; the values are in
  [the protocol specification](../protocol-spec/rdv-1.md) (§Auth). Refusals are
  answered with `rate_limited` + `retry_after`, except the malformed-frame
  budget, which answers nothing. The routing table has host-derived ceilings
  (global, per source address, per bucket and per bucket/group); a registration flood gets
  `overloaded` backpressure (`retry_after` advisory) instead of exhausting RAM.
  Replies are bounded too (at most four endpoints per peer, 32 KiB per frame),
  and every frame rejects unknown fields. The shipped units are sandboxed
  (systemd `DynamicUser`, syscall filter).
- **UPnP is opt-in and hardened** (`--upnp`): SSDP replies must come from a
  private LAN address and their `LOCATION` must be
  `http(s)://<private-IP-literal>/…` (no hostnames, external hosts or
  redirects). On a node with no LAN (a public VPS) it finds nothing and the node
  runs as usual. The mapping has a finite lease, renewed before expiry and
  removed on graceful shutdown, so a stopped or crashed node leaves no permanent
  router rule.

### What it is not

- **Not an anonymity network** — the node sees the `ip:port` a peer registers
  with (and echoes it in the `ack`), and a `query` response gives each peer the
  `ip:port` and `cert_fp` of the peers it returns. Hiding your IP from the node
  or your peers is out of scope.
- **Not a storage node and not a control plane** — it stores no file. It
  forwards the peers' **opaque TLS** for peers that no inbound NAT mapping
  reaches (token-gated buckets, unless `--relay-open-buckets`), without
  terminating or inspecting it: it sees no content, file name
  or credential, only the pairing (`cid` ↔ `cid`) and the byte volume. With
  `--no-relay`, file data flows only between directly reachable peers.
- **A private node is authentication, not a VPN** — it gates who may use the
  node as a rendezvous point and relay; the sync traffic is encrypted by the
  peers' own HTTPS/WSS session.

## TLS identity & pinning

The node keeps a persistent, self-signed TLS identity (ECDSA P-256), created on
first run and reused, so its fingerprint is stable and clients can pin it. By
default it lives at `$XDG_STATE_HOME/hsync/rendezvous/identity.pem`
(`~/.local/state/…`); set another path (e.g. a service directory) with
`--identity`:

```bash
# create (first run) and reuse (subsequent runs) the identity:
hsync-rendezvous run --identity /var/lib/hsync-rendezvous/identity.pem \
    --public-host rdv.example.com
```

Add each name or IP clients dial with `--public-host` (repeatable) when the
identity is first created, so clients that validate the hostname, not only the
fingerprint, accept the handshake. An existing file is loaded as-is: add names
later with `identity rotate --public-host`. The file is written `0600` in a
`0700` directory, and on load the node refuses a file whose key does not match
its certificate.

Read the fingerprint and distribute it to clients out of band:

```bash
hsync-rendezvous identity show --identity /var/lib/hsync-rendezvous/identity.pem
```

Clients authenticate the node by fingerprint: a terminal confirms the first
contact at a prompt, an unattended client pins it with
`--rendezvous-server-fingerprint` or trusts the first sighting with
`--rendezvous-server-tofu` (see the client `p2p-rendezvous` documentation).
`--ephemeral` writes no identity file, so clients cannot pin it.

To rotate the key (e.g. after a suspected compromise), use
[`identity rotate`](#identity-rotate) and restart the node.

## Diagnostics

The node writes two kinds of line to stderr, in one format: a UTC ISO 8601
timestamp, the process, the level and the message:

```text
2026-09-30T10:30:45.123Z - hsync-rendezvous[1234] warn: upnp no igd on lan port=443
2026-09-30T10:30:45.130Z - hsync-rendezvous[1234] debug: register ack cid=A1b2C3d4E5f6G7h8I9j0K bucket=shared
```

**Always on — node health (`warn` / `error`).** Events you must see without any
flag: a UPnP mapping that could not be created, an unwritable `--ready-file`, an
unexpected failure inside one QUIC session (isolated; the node keeps serving).
This channel never carries peer data. Repeated identical errors are throttled
and reported as `suppressed=<n>`.

**Opt-in — the full operation log (`debug`).** `--debug` (or
`HSYNC_RENDEZVOUS_DEBUG=1`) adds the whole request life cycle: connections,
frames, decisions, record changes, TTL sweeps and refusals, **including the peer
identity** (CID, bucket, IP, port). When enabled, the node says so once on the
always-on channel (`warn: peer data logging enabled`).

The node never writes either channel to disk itself. But `--debug` is a
**troubleshooting switch, never a deployment setting**: the shipped units hand
stderr to a log the operating system persists (the journal,
`/var/log/hsync-rendezvous.err` on macOS, the WinSW log on Windows), which would
become an on-disk record of peer activity. Enable it for the session you are
diagnosing, then remove it, and bound log retention
(`/etc/systemd/journald.conf`: `SystemMaxUse=`, `MaxRetentionSec=`, then
`journalctl -u hsync-rendezvous`; rotate the launchd file with `newsyslog`).

`--ready-file` writes the process PID once at least one listener is bound and
removes it on graceful shutdown, so tests and orchestrators can await readiness.
A path the node cannot write (missing directory, no permission, or an existing
file, even a stale one) fails with exit code 4. The Docker entrypoint removes a
stale file before starting, so a container killed ungracefully does not block
the next start.

## Signals and service manager

| Signal | Effect |
|---|---|
| `SIGINT`, `SIGTERM` | Graceful stop: listeners close, the readiness file is removed, exit code 0. |
| `SIGHUP` | Ignored: a closed terminal or dropped SSH session is not a stop request. |

There is no reload: the TLS identity and group keys are read at startup, so a
replacement takes a restart.

Under systemd the unit is `Type=notify` with a watchdog:

| Notification | When |
|---|---|
| `READY=1` | Every requested listener is bound (same condition as `--ready-file`). |
| `WATCHDOG=1` | Continuously, at half the unit's `WatchdogSec=`: a wedged event loop stops answering and the unit is restarted. |
| `STOPPING=1` | At the start of shutdown, so an intentional stop is not mistaken for a failure. |

Outside systemd (a container, launchd, Windows, a foreground run) these are
no-ops and `--ready-file` is the readiness signal.

## Metrics

The node publishes aggregate, peer-free counters on three sinks, all reporting
the same numbers: the systemd `STATUS=` line, an optional Prometheus text file
(`--stats-file`, `--stats-interval`) and an optional loopback `/metrics`
endpoint (`--metrics-port`, with a mandatory bearer token).

Every metric family and label, how to read them, capacity planning, PromQL
examples and alert rules are in [metrics.md](metrics.md). Enabling and scraping
the sinks is in [operations.md → Measure the node](operations.md#measure-the-node).

## Deploying as a service

[operations.md](operations.md) is the operating guide: supervision, readiness,
log bounds, identity backup and rotation, upgrades and the reachability probe.
This section lists the units it builds on.

The [Debian package](getting-started-deb.md) manages the systemd unit for you,
and the [Docker](getting-started-docker.md) and
[installer-script](getting-started-script.md) methods run the node in a
container. The ready-made units in `packaging/` are for a manual
[source install](getting-started-source.md):

| OS | Unit | Install |
|---|---|---|
| <img src="assets/os/linux.svg" alt="Linux" width="16" height="16"> Linux | `packaging/systemd/hsync-rendezvous.service` | `sudo cp … /etc/systemd/system/ && sudo systemctl daemon-reload && sudo systemctl enable --now hsync-rendezvous` — hardened (DynamicUser, syscall filter); group keys come from a systemd credential. |
| <img src="assets/os/apple.svg" alt="macOS" width="16" height="16"> macOS | `packaging/launchd/it.hsync.rendezvous.plist` | `sudo cp … /Library/LaunchDaemons/ && sudo launchctl bootstrap system …` — the shell wrapper exposes group keys as fd 3 only when `/etc/hsync-rendezvous/group-keys` exists, so a fresh unit starts open. |
| <img src="assets/os/windows.svg" alt="Windows" width="16" height="16"> Windows | `packaging/windows/hsync-rendezvous-service.xml` | WinSW v2: rename `WinSW-x64.exe` to `hsync-rendezvous-service.exe` next to the XML, adjust the venv path, then `.\hsync-rendezvous-service.exe install` + `start`. |

Edit the executable paths inside each unit to match your venv.

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| `configuration error: protected bucket(s) without a group key …` | You declared `--protected-bucket` without its key: pass `--keys-fd`/`HSYNC_RENDEZVOUS_KEYS_FD` or `--keys-file`/`HSYNC_RENDEZVOUS_KEYS_FILE` with a matching `bucket=<key>` line. |
| `configuration error: private node without any group key …` | You started a private node (`--private` / `HSYNC_RENDEZVOUS_PRIVATE=1`) without a key: pass a keys source with at least one `bucket=<key>` line. To run open instead, set `HSYNC_RENDEZVOUS_PRIVATE=0` (a commented-out line does not disable a setting another unit or drop-in provides). After repeated restarts, also run `systemctl reset-failed hsync-rendezvous`. |
| `configuration error: cannot open group keys file …` | `--keys-file` points at a missing or unreadable path: create the file and grant read access to the service account (`LocalService` on Windows). |
| `configuration error: --keys-fd and --keys-file are mutually exclusive` | Pass one key source only. |
| `configuration error: duplicate group key for bucket …` | The keys source lists the same bucket twice: keep one line per bucket. |
| `warn: group keys file permissions are too open` | The `--keys-file` file is group-writable or world-accessible: restrict it to `0600`/`0640` (the node keeps serving). |
| `error: cannot bind the QUIC/UDP listener … — permission denied` (or `the TLS/TCP listener …`) | You bound a privileged port (< 1024, e.g. the default 443) without root: use `--listen-port 8443` (any port ≥ 1024), run as root, or grant the capability (`sudo setcap cap_net_bind_service=+ep <hsync-rendezvous>`). The systemd unit already grants it. Exit code 3 happens only when **no** transport binds any port. |
| `error: cannot bind the QUIC/UDP listener … — address already in use` (or `the TLS/TCP listener …`) | Another process or node instance uses that port on **every** enabled transport: stop it, pick a free port with `--listen-port`, or disable the conflicting transport (`--no-tcp` if a co-hosted HTTPS server holds TCP 443). A conflict on **one** transport is skipped and the node keeps serving the other. |
| `error: cannot bind the QUIC/UDP listener … — the address is not available` (or `the TLS/TCP listener …`) | `--listen-host` is not a local interface address: use a local IP, or `0.0.0.0` for all of them. |
| Client gets `token_required` | The bucket is gated (declared `--protected-bucket`, or any bucket on a private node) and the client's token is missing or wrong: check the group key on the client. |
| Client gets `rate_limited` | A per-source budget was exceeded (limits and sizing in §Auth of the [protocol specification](../protocol-spec/rdv-1.md)): wait `retry_after` seconds; the refusal counts against the source. `hsync_rendezvous_limit_hits_total` ([metrics.md](metrics.md)) shows which budget. |
| Client gets `overloaded` | The node is at its host-derived routing-table ceiling (capacity backpressure, not an abuse signal): retry after `retry_after` seconds, or prefer another rendezvous. It is not counted against the source. |
| No UPnP mapping | UPnP is off by default. With `--upnp`, a router without IGD or a refused mapping leaves the node running and logs once (`warn: upnp no igd on lan port=…` or `warn: upnp mapping unavailable reason=…`): publish a public UDP endpoint another way or leave UPnP off. |
| `error: cannot write the readiness file …` (exit code 4) | `--ready-file` points at a path the node cannot create (missing directory, no permission, or an existing file): create or remove the path, or point the flag elsewhere. |
| `error: session failed` in the logs | One session failed unexpectedly and was isolated. Always-on diagnostics never contain a peer identity. |
| Need to see what the node is doing | Warnings and errors are already on stderr (and in the service log). Add `--debug` (or `HSYNC_RENDEZVOUS_DEBUG=1`) for the full operation log, peer identity included. |
