# HSYNC Rendezvous — Getting Started

`hsync-rendezvous` is the Internet rendezvous node of the HSYNC sync network: it
tells P2P clients which peers are currently online without storing anything. It
speaks the `rdv/1` protocol over QUIC/UDP and TLS/TCP (port 443 by default).

Pick **one** installation method below and follow it to a running node. They
are ordered from the simplest to the most involved. All of them give you the
same node.

| # | Method | Platform | Best for | Guide |
| - | ------ | -------- | -------- | ----- |
| 1 | **Installer script** (`install.sh` via `curl`) | <img src="assets/os/linux.svg" alt="Linux" width="16" height="16"> <img src="assets/os/apple.svg" alt="macOS" width="16" height="16"> | Least setup on a host with Docker: one command, TLS identity persisted | [Install with the script](getting-started-script.md) |
| 2 | **Docker / Compose** (manual) | <img src="assets/os/linux.svg" alt="Linux" width="16" height="16"> <img src="assets/os/apple.svg" alt="macOS" width="16" height="16"> | You already manage containers, or want to build the image yourself | [Docker](getting-started-docker.md) |
| 3 | **Debian/Ubuntu package** (`.deb`) | <img src="assets/os/debian.svg" alt="Debian" width="16" height="16"> <img src="assets/os/ubuntu.svg" alt="Ubuntu" width="16" height="16"> | A Debian/Ubuntu host without Docker, managed by systemd | [Debian package](getting-started-deb.md) |
| 4 | **RPM package** (`.rpm`) | <img src="assets/os/redhat.svg" alt="Red Hat" width="16" height="16"> <img src="assets/os/fedora.svg" alt="Fedora" width="16" height="16"> | A RHEL/Rocky/Alma/Fedora host without Docker, managed by systemd | [RPM package](getting-started-rpm.md) |
| 5 | **Windows installer** (`.exe`) | <img src="assets/os/windows.svg" alt="Windows" width="16" height="16"> | A Windows Server x64 host: per-machine install, registers a Windows service | [Windows installer](getting-started-windows.md) |
| 6 | **From source** (clone and run) |  | Development, or a host where you control the toolchain | [Run from source](getting-started-source.md) |
| 7 | **PyPI package** (`hsync-rendezvous`) | <img src="assets/os/linux.svg" alt="Linux" width="16" height="16"> <img src="assets/os/apple.svg" alt="macOS" width="16" height="16"> <img src="assets/os/windows.svg" alt="Windows" width="16" height="16"> | You already run Python 3.12–3.14 and prefer `pipx`/`uv` | [PyPI package](getting-started-pypi.md) |

## Requirements (all methods)

- Port 443 (or another port) reachable from the Internet over UDP and/or TCP;
  the node serves both transports on the same ports. Ports below 1024 need
  elevated privileges (the `.deb` unit grants `CAP_NET_BIND_SERVICE`; the
  container binds an unprivileged port internally).
- Optional: a UPnP-capable router for automatic port mapping (opt in with
  `--upnp`).
- Optional: a **second** inbound port (e.g. 53) if some clients' networks block
  443 on one transport — see `--listen-ports` in [usage.md](usage.md#run-options).

## How it works in one paragraph

A client registers itself with the node every 30 seconds and gets back an `ack`
with its observed public endpoint. To find peers, clients query the node and
receive a random sample of the peers registered in their bucket. Everything
lives in RAM with a 60-second TTL: stop the process and every trace of your
network is gone.

## Next

- Run it as-is for a **public** rendezvous point, or with `--private` for the
  closed rendezvous point of a community — see
  [usage.md](usage.md#private-node-authenticated-rendezvous).
- Point clients at it with `hsync p2p --rendezvous-server <host>`
  ([client p2p rendezvous guide](https://github.com/albertsdk/hsync-client/blob/main/docs/p2p-rendezvous.md)).
