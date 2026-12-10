# Getting Started — PyPI package

This page installs `hsync-rendezvous` from
[PyPI](https://pypi.org/project/hsync-rendezvous/) into an isolated Python
environment. Use it when the host already runs Python 3.12–3.14 and you prefer
the standard Python tooling to a container or a distribution package.

> **Another method instead?** The [Getting Started](getting-started.md) chooser
> lists every option: installer script, Docker/Compose, `.deb`, `.rpm`, Windows
> installer and source.

## Prerequisites

- Linux, macOS or Windows with Python 3.12, 3.13 or 3.14
- [`pipx`](https://pipx.pypa.io/) (recommended) or
  [`uv`](https://docs.astral.sh/uv/)
- A port reachable from the Internet over UDP and/or TCP (443 by default); ports
  below 1024 need privileges, so use `--listen-port 8443` unless the host can
  bind 443

## Install

```bash
pipx install hsync-rendezvous
```

With `uv`:

```bash
uv tool install hsync-rendezvous
```

## Verify the installation

```bash
hsync-rendezvous --version
```

## Run the node

```bash
hsync-rendezvous run --listen-port 8443
```

The node creates its TLS identity on first run at the standard state path and
reuses it, so the fingerprint stays stable across restarts. Print it to pin on
clients:

```bash
hsync-rendezvous identity show
```

Every option — `--listen-ports`, `--no-relay`, `--protected-bucket`,
`--metrics-port` and the rest — is documented in the
[usage reference](usage.md#run-options).

## Manage and update

```bash
pipx upgrade hsync-rendezvous
pipx uninstall hsync-rendezvous
```

## Next

- Keep the process under your own supervisor when installing from PyPI; the
  packaged systemd unit and the readiness/watchdog contract are covered in the
  [Operations Guide](operations.md).
- Point clients at the node with `hsync p2p <host>`
  ([client p2p rendezvous guide](https://github.com/albertsdk/hsync-client/blob/main/docs/p2p-rendezvous.md)).

## Notes

- `hsync-rendezvous` depends on the matching `hsync-common` release (the shared
  protocol library), so `pipx` installs and upgrades both together.
- `uvloop` is installed on Linux/macOS only; Windows uses the default asyncio
  loop.
