# Getting Started — Method 2: Docker / Compose (manual)

Use this method when you already manage containers or want to build the image
yourself. For the one-command installer, see
[Method 1: installer script](getting-started-script.md).

## Prerequisites

- <img src="assets/os/linux.svg" alt="Linux" width="16" height="16"> <img src="assets/os/apple.svg" alt="macOS" width="16" height="16"> Linux or macOS with Docker Engine or Docker Desktop running
- Docker Compose v2 (`docker compose version`)
- A host port reachable from the Internet (443 by default), mapped for both
  QUIC/UDP and TLS/TCP

## Install

### With the released image (manual Compose)

Download `compose.yaml` from the release, create a private `.env` beside it, and
start it:

```dotenv
HSYNC_RENDEZVOUS_IMAGE=ghcr.io/albertsdk/hsync-rendezvous:v1.0.0
HSYNC_RENDEZVOUS_IDENTITY=/var/lib/hsync-rendezvous/identity.pem
# Private node / protected buckets (optional):
#HSYNC_RENDEZVOUS_KEYS_PATH=/secure/path/group-keys
#HSYNC_RENDEZVOUS_KEYS_FILE=/keys
#HSYNC_RENDEZVOUS_PROTECTED_BUCKETS=shared,home
#HSYNC_RENDEZVOUS_PRIVATE=1
# The data relay serves token-gated buckets. Uncomment to relay open buckets
# too, or to make this a discovery-only node:
#HSYNC_RENDEZVOUS_RELAY_OPEN_BUCKETS=1
#HSYNC_RENDEZVOUS_RELAY=0
```

The keys file carries one `bucket=<hex-key>` line per bucket; the format and
rotation are in [usage.md → Group keys](usage.md#group-keys---keys-fd----keys-file).
`HSYNC_RENDEZVOUS_PROTECTED_BUCKETS` lists the buckets to gate; every other
bucket stays open. `HSYNC_RENDEZVOUS_PRIVATE=1` gates every bucket in the keys
file — see
[usage.md → Private node](usage.md#private-node-authenticated-rendezvous).

The container binds the unprivileged port `8443`; the host maps
`RENDEZVOUS_HOST_PORT` (default `443`) to it for both transports. A tag can
move, so resolve it to a digest, verify that digest's signature (signed keyless
by the release workflow) and put the same digest in `.env`:

```bash
chmod 600 .env compose.yaml
docker pull ghcr.io/albertsdk/hsync-rendezvous:v1.0.0
image="$(docker image inspect --format '{{index .RepoDigests 0}}' \
  ghcr.io/albertsdk/hsync-rendezvous:v1.0.0)"
cosign verify \
  --certificate-identity-regexp '^https://github\.com/albertsdk/hsync-rendezvous/\.github/workflows/release\.yml@refs/(heads|tags)/.*$' \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com \
  "$image" &&
  sed -i "s|^HSYNC_RENDEZVOUS_IMAGE=.*|HSYNC_RENDEZVOUS_IMAGE=$image|" .env &&
  mkdir -p hsync-data &&
  docker compose config --quiet &&
  docker compose up -d
```

The [`install.sh`](getting-started-script.md) path runs this verification for
you.

### Quick container (diagnostic only)

A temporary `docker run` for a short smoke test:

```bash
mkdir -p hsync-data
docker run --rm -d --name hsync-rendezvous-test \
  -p 443:8443/udp -p 443:8443/tcp \
  --user "$(id -u):$(id -g)" \
  -v "$(pwd)/hsync-data:/var/lib/hsync-rendezvous" \
  ghcr.io/albertsdk/hsync-rendezvous:v1.0.0 run --listen-port 8443
docker logs hsync-rendezvous-test
docker stop hsync-rendezvous-test
```

### Serve a second port (optional)

The shipped Compose maps a single host port. To also serve clients whose
network blocks 443 on one transport, listen on a second internal port and map
it to another host port:

```yaml
command: ["run", "--listen-host", "0.0.0.0", "--listen-ports", "8443,5353"]
ports:
  - "443:8443/udp"
  - "443:8443/tcp"
  - "53:5353/udp"
  - "53:5353/tcp"
```

See `--listen-ports` in [usage.md](usage.md#run-options).

### Build the image from source

To build from source, follow the build steps in
[Contributing](../CONTRIBUTING.md).

`./docker.sh` also supports `stop`, `restart`, `status`, `logs -f`, `shell` and
`clean`, and persists the identity under `./hsync-data`. Environment variables
select the public port (`RENDEZVOUS_HOST_PORT`), private mode
(`HSYNC_RENDEZVOUS_PRIVATE=1`) and the group keys
(`HSYNC_RENDEZVOUS_KEYS_PATH=/path/to/group-keys`). Run `./docker.sh --help`.

## Verify the node is running

```bash
docker compose ps
docker compose logs | grep -i fingerprint
```

`docker compose ps` also reports health: `healthy` means at least one listener
is bound, not merely that the container is up.

If the log only repeats `operation not permitted` for `/entrypoint.sh`, Docker is
installed as a snap, which cannot start any container with `no-new-privileges`.
Use the Docker Engine packages from docker.com; removing the option from
`security_opt` also works, at the price of that protection.

## Manage and update

```bash
docker compose logs -f
docker compose restart
docker compose down
docker compose up -d
```

`docker compose down` does not delete the identity directory. To update, pull the
new image tag (or rebuild with `./docker.sh build`) and bring the stack up again.

## Next

- Prefer the automated installer? [Installer script](getting-started-script.md).
- No Docker host? [Debian package](getting-started-deb.md) or
  [run from source](getting-started-source.md).
