# HSYNC Rendezvous — FAQ

Short answers to common operator questions. For every option, environment
variable and default see [usage.md](usage.md); for day-2 tasks see
[operations.md](operations.md).

## Why does my client abort with "Rendezvous '…' trust failed: the certificate fingerprint does not match the accepted pin"?

A client that connected before now stops with:

```text
ERROR: Rendezvous '<host>:<port>' trust failed: the certificate fingerprint
does not match the accepted pin (possible man-in-the-middle).
The rendezvous presented this SHA256 fingerprint:
  sha256:<new-fingerprint>
```

The client also prints the known-hosts file that holds the pin and the exact
`hsync trust rendezvous-server add` / `hsync trust rendezvous-server remove`
commands to unblock itself.

**Why.** Clients authenticate the node's self-signed certificate by
fingerprint: they confirm it at the prompt (default `ask` policy) or, with
`--rendezvous-server-tofu`, remember the first one they see for `<host>:<port>`
and refuse any later change. A restart keeps the fingerprint, so a mismatch
means the operator rotated the identity, pointed the node at another identity
file, or runs it with `--ephemeral` (a fresh key at every start). It can also
be a real man-in-the-middle.

**Operator fix.** Keep the persistent identity (the default), read its
fingerprint and give it to clients:

```bash
hsync-rendezvous identity show --identity /var/lib/hsync-rendezvous/identity.pem
```

Clients then pin it with `--rendezvous-server-fingerprint <fingerprint>` (or
confirm it once at the prompt).

**Client fix, after a change you expected.** Accept the new fingerprint:

```bash
hsync p2p --rendezvous-server HOST -b BUCKET --rendezvous-server-fingerprint NEW_FINGERPRINT
```

or forget the stale pin with `hsync trust rendezvous-server remove` (the client
prints the exact command). Pins live in the client's
`rendezvous_server_known_hosts.json` under `$XDG_STATE_HOME/hsync/` (or
`~/.local/state/hsync/`), or in the file named by
`HSYNC_RENDEZVOUS_SERVER_TRUST_FILE`; the client prints the path whenever it
pins.

**Never** accept a fingerprint you cannot explain: a mismatch is exactly what
the pin protects against.

## Why does closing the terminal or dropping the SSH session not stop the node?

By design: `SIGHUP` is ignored, so an unattended node keeps serving. It stops
on `SIGINT`/`SIGTERM` (what Ctrl+C and `systemctl stop` send) and exits 0; see
[Signals](usage.md#signals-and-service-manager).

If the node did disappear, the session is not the cause:

```bash
systemctl status hsync-rendezvous.service
sudo journalctl -u hsync-rendezvous.service
uptime -s
sudo journalctl -k | grep -i "killed process"
```

A climbing restart counter means a crash (the journal holds the `warn`/`error`
line behind it), a recent boot means the host restarted, and a `killed process`
line means the OOM killer. A reboot or OOM kill leaves no traceback in the
node's log; an enabled unit is brought back by systemd.

A foreground run has no restart policy, limits, sandbox or journal, so it is not
a deployment: see
[operations.md](operations.md#start-it-and-keep-it-running).

## What is `--public-host` for?

`hsync p2p` authenticates the node by certificate fingerprint, not by hostname,
so a client reaches the node with or without this flag.

It matters for a TLS client that *does* verify the hostname (a generic QUIC/TLS
tool, or an implementation that does not pin the fingerprint). Without it, and
when the node binds `0.0.0.0`/`::`, the certificate name falls back to the
placeholder `hsync-rendezvous`, so such a client rejects the handshake
(`Error: 298`). Add every name or IP that clients dial:

```bash
hsync-rendezvous run --identity /var/lib/hsync-rendezvous/identity.pem \
    --public-host rdv.example.net
```

`--public-host` is repeatable. On `run` it applies only when the identity file
is created; to change the names of an existing identity use
`identity rotate --public-host …` (next section), which changes the fingerprint.

## How do I rotate the node identity without breaking clients?

Follow [Rotate the identity](operations.md#rotate-the-identity): rotate, restart
the node, and give clients both fingerprints during the change window. A node
started with `--ephemeral` changes fingerprint at *every* restart: do not pin
it.

## I ran a *public* node — do clients need a fingerprint?

Not necessarily: on a terminal the client confirms the fingerprint once at the
prompt and remembers it; an unattended client uses `--rendezvous-server-tofu`.
Pin it with `--rendezvous-server-fingerprint` when the identity must be
verified out of band.

## A client keeps logging "Waiting for peers to join"

Nothing is wrong: the node is reachable but no peer is registered in the bucket
yet. See the client's
[FAQ — p2p Mode](https://github.com/albertsdk/hsync-client/blob/main/docs/faq-p2p.md).

A trust failure never produces that message: the client stops using the node
until the fingerprint is pinned and keeps syncing on the local network.

## Some clients cannot reach my node even though it is up

The node serves **QUIC/UDP and TLS/TCP on the same port(s)** with the same
self-signed TLS 1.3 identity. Clients race both (default `auto`) and keep the
winner, so a network that blocks outbound UDP 443 still reaches the node over
TLS/TCP 443 with no change on the node.

If only some clients fail, their network may block the port itself. Add a
second port (443 **and** 53 share one routing table) and open both in the host
firewall:

```bash
hsync-rendezvous run --listen-ports 443,53
```

On a packaged install, set the same option through a unit or Compose override
(see the Debian, Windows or Docker guide). `--no-udp` makes the node
TLS/TCP-only, `--no-tcp` QUIC-only; disabling both is a configuration error
(exit 2). Clients pick the transport with
`--rendezvous-transport auto|quic|tcp` (env `HSYNC_RENDEZVOUS_TRANSPORT`). See
`--listen-ports` and the transport switches in [usage.md](usage.md#run-options).

## Peers discover each other but never sync (mobile data, hotspot, CGNAT)

Peers behind carrier-grade NAT have no inbound address: discovery works, then
the slave logs `No reachable endpoint for master …`. The node relays such
peers only for a token-gated bucket. Protect their bucket with a group key
([Group keys](usage.md#group-keys---keys-fd----keys-file)):

```bash
hsync-rendezvous run --protected-bucket shared --keys-file /secure/path/group-keys
```

or, to relay open buckets for anyone who can reach the node, start it with
`--relay-open-buckets` (`HSYNC_RENDEZVOUS_RELAY_OPEN_BUCKETS=1`). Check also
that the node does not run with `--no-relay`.

Both clients then log `[RELAY]` and sync through the node. The relay forwards
the peers' TLS verbatim: it never sees content, names or credentials, but it
does see which devices are paired and how many bytes they exchange.

The relay is bounded: `--relay-bandwidth` (KiB/s, default 8192, split among
concurrent sources), `--relay-session-bytes` (default 4 GiB),
`--relay-session-seconds` (default 3600) and `--relay-idle-timeout` (default
120 s). A session that reaches a cap is closed and the client pairs again. To
keep a node discovery-only, use `--no-relay` (or `HSYNC_RENDEZVOUS_RELAY=0`):
relay requests are answered with `relay_unavailable`. See
[usage.md](usage.md#run-options).

## Why does the binary abort with "GLIBC … not found" on another machine?

A standalone executable built with `./compile.sh` (default `native` target) and
copied to another machine dies before printing anything:

```text
[PYI-1111637:ERROR] Failed to load Python shared library
'/tmp/_MEI0010f654EX8vvI/libpython3.14.so.1.0':
/lib/x86_64-linux-gnu/libm.so.6: version `GLIBC_2.38' not found
(required by /tmp/_MEI0010f654EX8vvI/libpython3.14.so.1.0)
```

**Why.** `native` bundles the build machine's own Python and C library, and
glibc is only backwards compatible: a binary built on glibc 2.43 cannot start
on 2.35 (Ubuntu 22.04) or 2.36 (Debian 12). `-t deb` does not help: it packages
the same host payload and only moves the failure to `dpkg -i`.

**Fix.** Cross-build inside a Debian 12 container (glibc floor **2.35**), then
install on the target:

```bash
uname -m   # x86_64 → amd64; aarch64 → arm64; armv7l → armhf
./compile.sh -t deb-all
# → dist/deb/hsync-rendezvous_<ver>_<arch>.deb (needs Docker + qemu)
scp dist/deb/hsync-rendezvous_*_amd64.deb TARGET_HOST:/tmp/
ssh TARGET_HOST 'sudo dpkg -i /tmp/hsync-rendezvous_*_amd64.deb'
```

`TARGET_HOST` is the SSH host of the destination; pick the architecture from
the failing path in the error (`/lib/x86_64-linux-gnu/` → `amd64`).

To run it without installing, unpack the package:

```bash
dpkg-deb -x dist/deb/hsync-rendezvous_*_amd64.deb /tmp/hsync-rendezvous-bin
/tmp/hsync-rendezvous-bin/usr/lib/hsync-rendezvous/hsync-rendezvous --version
```

**Without Docker**, run `./compile.sh` on the destination machine (Python 3.12+
and the build dependencies in `CONTRIBUTING.md`).

**Which hosts work.** The package needs `libc6 >= 2.35`: Debian 12 and Ubuntu
22.04 or newer. Debian 11 and Ubuntu 20.04 (glibc 2.31) do not: build on the
machine itself. Check with `ldd --version | head -1`. A successful `dpkg -i`
does not prove the node starts, because the package's `libc6` dependency does
not account for the bundled Python.

## Why does the installer fail with "open .../.env: permission denied"?

```text
open /home/USER/.local/share/hsync-rendezvous/.env: permission denied
```

The snap-packaged `docker` cannot read hidden paths under `$HOME`, and the
default install directory `~/.local/share/hsync-rendezvous` is hidden. The
installer falls back to `$HOME/hsync-rendezvous`; an explicit `--install-dir`
under a hidden path is refused. Or install Docker Engine instead of the snap:
see
[Getting Started — Docker installed as a snap](getting-started-script.md#docker-installed-as-a-snap).

## Why does the installer stop with "required command not found: docker"?

```text
Error: required command not found: docker
```

The installer needs Docker Engine (or Docker Desktop) and the Compose v2
plugin. It never installs Docker: it prints the install commands for your
platform and stops without writing anything.

Install Docker, start the daemon (`sudo systemctl enable --now docker`), add
your user to the `docker` group (`sudo usermod -aG docker "$USER"`, then log
out and back in) and re-run the same command. `Error: Docker Compose v2 is
required` means the Compose v2 plugin is missing; Compose v1 (`docker-compose`)
is not supported.

Prefer no Docker? Use the [Debian package](getting-started-deb.md) or
[run from source](getting-started-source.md). See also
[Getting Started — Prerequisites](getting-started-script.md#prerequisites).

## Why does the installer stop with "required command not found: cosign"?

```text
Error: required command not found: cosign
```

The installer verifies the image's Sigstore signature and needs `cosign`. It
prints the install command for your platform and stops **before writing any
file**.

Install the latest `cosign` and re-run. Releases are signed with cosign v3
bundles, so a v2 binary reports no signature even when the release is intact.
See [Getting Started — Install cosign](getting-started-script.md#install-cosign).

To skip the check (the image is then trusted on the registry reference alone),
forward `--no-verify`:

```bash
curl -fsSL https://github.com/albertsdk/hsync-rendezvous/releases/latest/download/install.sh \
  | bash -s -- --no-verify
```
