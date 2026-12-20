<p align="center">
  <img src="docs/assets/hsync-rendezvous-social-preview.png" alt="HSYNC Rendezvous — Peer-to-peer sync across networks. Stateless, no-log peer discovery with an encrypted relay. It never sees your files. Docker, Debian/Ubuntu, RHEL, Windows. Example commands: run a public node, run a private node with group keys, show the node fingerprint, point a peer at the node.">
</p>

<p align="center">
  <a href="docs/getting-started.md">Install</a> ·
  <a href="docs/usage.md">Usage</a> ·
  <a href="protocol-spec/rdv-1.md"><code>rdv/1</code> specification</a> ·
  <a href="https://github.com/albertsdk/hsync">HSYNC ecosystem</a>
</p>

<p align="center">
  <a href="https://github.com/albertsdk/hsync-rendezvous/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/albertsdk/hsync-rendezvous/ci.yml?branch=main&amp;label=CI&amp;logo=github" alt="CI build status"></a>
  <a href="https://codecov.io/gh/albertsdk/hsync-rendezvous"><img src="https://codecov.io/gh/albertsdk/hsync-rendezvous/graph/badge.svg?branch=main" alt="Test coverage"></a>
  <a href="https://github.com/albertsdk/hsync-rendezvous/releases/latest"><img src="https://img.shields.io/github/v/release/albertsdk/hsync-rendezvous?sort=semver&amp;label=release" alt="Latest release"></a>
  <a href="https://github.com/albertsdk/hsync-rendezvous/pkgs/container/hsync-rendezvous"><img src="https://img.shields.io/badge/ghcr.io-hsync--rendezvous-2496ED?logo=docker&amp;logoColor=white" alt="Container image on ghcr.io"></a>
  <a href="LICENSE"><img src="https://img.shields.io/github/license/albertsdk/hsync-rendezvous?label=license" alt="License: BSD-3-Clause"></a>
  <a href="https://www.python.org/"><img src="https://img.shields.io/badge/stack-Python_3-3776AB?logo=python&amp;logoColor=white" alt="Technology stack: Python 3"></a>
</p>

---

**HSYNC Rendezvous lets HSYNC peers on different networks find each other.**
The [HSYNC Client](https://github.com/albertsdk/hsync-client)'s
[p2p Mode](https://github.com/albertsdk/hsync-client/blob/main/docs/p2p-mode.md)
discovers peers over mDNS on a local network; a rendezvous node extends the same
mode across the Internet. Think of it as an **address book, not a post office**:
file data flows directly between peers, and only two peers that no direct path
can reach fall back to relaying their encrypted traffic through the node.

> [!NOTE]
> **You do not need a rendezvous node** when all your devices are on one local
> network (mDNS finds them) or when they sync through an
> [HSYNC Server](https://github.com/albertsdk/hsync-server), which is already
> their meeting point.

## What makes HSYNC Rendezvous different

| | Feature | What it means for you |
| --- | --- | --- |
| 🧠 | **Stateless and no-log** | The routing table lives in RAM with a short TTL; no peer data (IPs, device IDs, timestamps) is ever written to disk. Stop the process and every trace of the network is gone. |
| 🔒 | **A relay that cannot read** | When no direct path exists, the node forwards the peers' end-to-end TLS without terminating it: content, file names, and credentials stay invisible. Disable it with `--no-relay`, or cap its bandwidth. |
| 🔑 | **Private nodes, no accounts** | `--private` authenticates every frame against a group key, or `--protected-bucket` gates only the buckets you name. Refusals never reveal whether a bucket exists. |
| 🌐 | **Gets through firewalls** | QUIC/UDP and TLS/TCP on port 443, several ports at once (for example 443 and 53), built-in STUN, and optional UPnP. |
| 📌 | **Verifiable identity** | The node keeps one stable TLS identity whose fingerprint clients pin, so a public node is verifiably yours. `--ephemeral` keeps it in memory instead. |
| 📊 | **Observable without leaking** | Aggregate Prometheus metrics on a loopback, token-protected endpoint; the optional `--debug` log is the only output that can contain peer identity. No telemetry. |
| 📜 | **One open protocol** | The [`rdv/1` specification](protocol-spec/rdv-1.md) is the single source of truth: every frame has a strict schema, and every implementation must be byte-identical on the wire. |

**Status:** v1 (Python + aioquic) is complete and stable, and it is the
implementation clients talk to today. A C port is planned as an additive v2 for
higher handshake throughput (see the
[repository layout](CONTRIBUTING.md#repository-layout)).

## Getting started

| I want to… | Guide |
| --- | --- |
| Install with Docker on a host that has Docker | [Installer script](docs/getting-started-script.md) or [Docker / Compose](docs/getting-started-docker.md) |
| Install on Debian / Ubuntu | [Debian package](docs/getting-started-deb.md) (hardened systemd unit) |
| Install on Fedora / RHEL / Rocky / Alma | [RPM package](docs/getting-started-rpm.md) |
| Install on Windows | [Windows installer](docs/getting-started-windows.md) (per-machine service) |
| Install with `pipx` or `uv` | [PyPI package](docs/getting-started-pypi.md) |
| Run from a clone for development | [From source](docs/getting-started-source.md) |

The [Getting Started](docs/getting-started.md) chooser compares the methods. Point
clients at the node with `--rendezvous-server` (see the client
[p2p rendezvous guide](https://github.com/albertsdk/hsync-client/blob/main/docs/p2p-rendezvous.md)).

## Documentation

| Document | What it covers |
| -------- | -------------- |
| [Getting Started](docs/getting-started.md) | Choose an install method and run the node |
| [Usage reference](docs/usage.md) | `run` options, environment variables, group keys, private nodes, privacy/security model, services, diagnostics |
| [Metrics reference](docs/metrics.md) | Every aggregate the node exposes, its labels and meaning, capacity planning, PromQL queries and alert rules |
| [Operations](docs/operations.md) | Supervision, watchdog, log bounds, metric sinks, identity backup/rotation, upgrades, reachability probe |
| [`rdv/1` specification](protocol-spec/rdv-1.md) | Wire protocol — the single source of truth |
| [Benchmarks](bench/README.md) | L1–L5 measurement scope and methodology |
| [Black-box suite](tests/README.md) | Language-neutral wire/CLI contract tests |
| [Contributing](CONTRIBUTING.md) | Development setup, toolchain, tests and contribution guidelines |
| [Contributors](CONTRIBUTORS.md) | People who contribute to HSYNC |
| [Report an issue](https://github.com/albertsdk/hsync-rendezvous/issues) | Open development and bug tracking |

## Associated Ecosystem Components

The other components of the HSYNC ecosystem:

- [HSYNC Main](https://github.com/albertsdk/hsync/blob/main/README.md) — Umbrella repository and project overview.
- [HSYNC Desktop](https://github.com/albertsdk/hsync-desktop/blob/main/README.md) — Desktop GUI front-end.
- [HSYNC Server](https://github.com/albertsdk/hsync-server/blob/main/README.md) — Central sync hub: REST API, WebSocket relay, file storage.
- [HSYNC Client](https://github.com/albertsdk/hsync-client/blob/main/README.md) — Reference client agent: the `hsync` CLI and its sync engine.
- [HSYNC Common](https://github.com/albertsdk/hsync-common/blob/main/README.md) — Shared library: data models, protocol, delta transfer, hashing.
- HSYNC Android — Android client app. *(in development; repository not yet public)*

## Security & Vulnerability Reporting

The rendezvous sits at the Internet edge, so security reports are taken seriously.
Please use GitHub's **Private Vulnerability Reporting** rather than a public issue:

👉 **[Report a vulnerability](https://github.com/albertsdk/hsync-rendezvous/security/advisories/new)**

See our [Security Policy](SECURITY.md) for supported versions and hardening guidance.

## A note from the maintainer

HSYNC started from a personal need: replicating a folder from a PC or an Android
device to a NAS, mainly for backup. None of the tools I tried met all my
requirements, so I built one, and used it to learn the languages, algorithms,
and frameworks involved along the way. What began as a hobby has grown into a
complete ecosystem under continuous development.

HSYNC is developed in spare time. Please keep that in mind when you open an
issue or a pull request: we are all doing our best to build something useful
together.

## License & disclaimer

Distributed under the [BSD 3-Clause License](LICENSE).

> [!WARNING]
> **The rendezvous exposes a network service.** Misconfiguration, software defects
> or unexpected conditions may expose your rendezvous metadata or make the node
> unavailable. Run it in a controlled environment and review the
> [privacy and anonymity model](docs/usage.md#privacy-and-anonymity-model).

This disclaimer supplements, and does not replace, the warranty disclaimer and
limitation of liability of the [BSD 3-Clause License](LICENSE): the software is
provided "as is", without warranty of any kind.
