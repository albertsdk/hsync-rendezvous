# Getting Started — PyPI package

This page installs `hsync-rendezvous` from
[PyPI](https://pypi.org/project/hsync-rendezvous/) into an isolated Python
environment. Use it when the host already runs Python 3.12–3.14 and you prefer
Python tooling to a container or a distribution package. For other methods, see
the [Getting Started](getting-started.md) chooser.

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

The node creates its TLS identity on first run and reuses it, so the
fingerprint stays stable across restarts. Print it to pin on clients:

```bash
hsync-rendezvous identity show
```

Every option is in the [usage reference](usage.md#run-options).

## Manage and update

```bash
pipx upgrade hsync-rendezvous
pipx uninstall hsync-rendezvous
```

## Next

- Keep the process under your own supervisor; the readiness/watchdog contract
  is in the [Operations Guide](operations.md).
- Point clients at the node with `hsync p2p --rendezvous-server <host>`
  ([client p2p rendezvous guide](https://github.com/albertsdk/hsync-client/blob/main/docs/p2p-rendezvous.md)).

## Notes

- `pipx` installs and upgrades the matching `hsync-common` release together
  with the node.
