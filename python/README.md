# HSYNC Rendezvous — Python implementation (v1)

In-memory, zero-knowledge P2P rendezvous node for HSYNC, speaking the `rdv/1`
wire protocol (see [`../protocol-spec/rdv-1.md`](../protocol-spec/rdv-1.md)).

## Status

**v1 complete**: QUIC and TLS/TCP listeners with a persisted or in-memory TLS
identity, protected buckets, rate limits, STUN-echo, UPnP port mapping and an
in-memory data relay for token-gated buckets. The node never logs peer data.

## Run

```bash
python -m hsync_rendezvous run --listen-host 0.0.0.0 --listen-port 443
```

Protected buckets, group keys, service deployment and the full option list:
[`../docs/usage.md`](../docs/usage.md). To install the node, see
[Getting Started](../docs/getting-started.md).

## Build (standalone binary)

```bash
cd python
./compile.sh            # → python/dist/linux-amd64/hsync-rendezvous
```

This script builds binaries only. The repository-root
[`../compile.sh`](../compile.sh) is the entry point for the user-facing
artifacts: `native` (host standalone), `rpi` (Raspberry Pi armhf/arm64),
`deb`/`deb-all` and `rpm`/`rpm-all`.
