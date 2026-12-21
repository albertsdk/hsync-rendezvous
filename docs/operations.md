# Operating a rendezvous

How-to for a node installed from the Debian/Ubuntu package and supervised by the
packaged systemd unit (installation: [getting started](getting-started-deb.md);
CLI, environment variables and units: [usage.md](usage.md)).

A node needs a supervisor (never a foreground shell), a bounded log without
the debug channel, a probe from **outside** the host, and the aggregate counters
([Measure the node](#measure-the-node)).

## Start it and keep it running

The package installs the unit but does not enable it.

```bash
sudo systemctl enable --now hsync-rendezvous.service
sudo systemctl status hsync-rendezvous.service
```

Never start the node with `sudo hsync-rendezvous run` in an SSH session: only
the unit gives it a restart policy, a filesystem sandbox, the group keys as a
credential and a log that outlives the session.

## Read the state of the unit

```bash
systemctl is-enabled hsync-rendezvous.service
systemctl is-active hsync-rendezvous.service
systemctl show -p NRestarts hsync-rendezvous.service
sudo journalctl -u hsync-rendezvous.service -n 50
```

`active` means a listener is bound and the node announced readiness, not just
that a process exists. `NRestarts` above zero means something is failing at
runtime: read the journal's `warn`/`error` lines instead of waiting for clients
to report it.

## Probe it from outside

Only a request from another host shows that clients can reach the node: a
security group, a changed firewall rule, a lost NAT mapping or a filtered port
all leave a healthy process that nobody can reach.

The probe is a handshake from a host that is **not** the node (the
[`hsync` client](https://github.com/albertsdk/hsync-client) must be installed
there):

```bash
hsync trust rendezvous-server fingerprint RENDEZVOUS_HOST:443
```

It tries QUIC, then TLS/TCP, exits non-zero when neither completes, and prints
the fingerprint it received (the value you give clients), so it also detects an
identity change. To run it on a schedule, add a timer on the monitoring host:

```bash
sudo tee /usr/local/bin/hsync-rendezvous-probe >/dev/null <<'EOF'
#!/bin/sh
exec hsync trust rendezvous-server fingerprint "$1"
EOF
sudo chmod 755 /usr/local/bin/hsync-rendezvous-probe
```

```bash
sudo tee /etc/systemd/system/hsync-rendezvous-probe.service >/dev/null <<'EOF'
[Unit]
Description=Reachability probe for the HSYNC rendezvous

[Service]
Type=oneshot
ExecStart=/usr/local/bin/hsync-rendezvous-probe RENDEZVOUS_HOST
EOF
```

```bash
sudo tee /etc/systemd/system/hsync-rendezvous-probe.timer >/dev/null <<'EOF'
[Unit]
Description=Probe the HSYNC rendezvous every five minutes

[Timer]
OnBootSec=2min
OnUnitActiveSec=5min

[Install]
WantedBy=timers.target
EOF
sudo systemctl daemon-reload
sudo systemctl enable --now hsync-rendezvous-probe.timer
```

A failed probe is a failed unit: point `OnFailure=` at your alerting unit, or
run the same command from your monitoring system.

## Measure the node

Three sinks report the same aggregates (reference: [metrics.md](metrics.md)):
the systemd `STATUS=` line (always on), a Prometheus text file and a loopback
`/metrics` endpoint. Enable the last two in a drop-in.

Mint the endpoint's bearer token (its only authorization, at least 32
characters):

```bash
sudo sh -c 'openssl rand -hex 32 > /etc/hsync-rendezvous/metrics-token'
sudo chmod 0600 /etc/hsync-rendezvous/metrics-token
```

```bash
sudo systemctl edit hsync-rendezvous.service
```

```ini
[Service]
Environment=HSYNC_RENDEZVOUS_STATS_FILE=/var/lib/hsync-rendezvous/stats.prom
ExecStart=
ExecStart=/bin/sh -c 'exec /usr/bin/hsync-rendezvous run --listen-host 0.0.0.0 --listen-port 443 --identity /var/lib/hsync-rendezvous/identity.pem --keys-fd 5 5<"${CREDENTIALS_DIRECTORY}/group-keys" --metrics-port 9101 --metrics-token-fd 6 6<"${CREDENTIALS_DIRECTORY}/metrics-token"'
```

```bash
sudo systemctl daemon-reload
sudo systemctl restart hsync-rendezvous.service
systemctl show -p StatusText hsync-rendezvous.service
```

`StatusText` carries a live summary
(`conn=3/57 quic=2 tcp=1 peers=1203/1240 relay=4/9 refused=12`): the simplest
monitoring needs nothing else.

To scrape from Prometheus on another host, keep the token in a file there:

```yaml
scrape_configs:
  - job_name: hsync-rendezvous
    static_configs:
      - targets: ["NODE_HOST:9101"]
    authorization:
      credentials_file: /etc/prometheus/hsync-rendezvous-token
```

Reach a remote node through an SSH tunnel or a proxy and never publish the
port: the endpoint speaks plain HTTP, so the token travels in clear.

With node_exporter instead, skip the `/metrics` flags and point its textfile
collector at `/var/lib/hsync-rendezvous`
(`--collector.textfile.directory=/var/lib/hsync-rendezvous`).

Queries and alert rules: [metrics.md](metrics.md#queries-and-alerts).

## Bound the log

Without `--debug` the node writes only peer-free `warn`/`error` lines, which
the unit sends to the journal. Bound the journal on the node's host:

```bash
sudo systemctl edit systemd-journald
```

```ini
[Journal]
SystemMaxUse=200M
MaxRetentionSec=2week
```

```bash
sudo systemctl restart systemd-journald
```

Never add `--debug` to the unit: its lines carry peer identity (CID, bucket,
IP, port) and the journal is on disk, so the no-log node would record its
peers. Use `--debug` interactively, only while diagnosing (see
[Diagnostics](usage.md#diagnostics)).

## Back up the identity

The TLS identity is the node's only persistent state: lose it and every
client that pinned its fingerprint refuses the node.

```bash
sudo install -d -m 0700 /var/backups/hsync-rendezvous
sudo cp --preserve=mode,timestamps \
    /var/lib/hsync-rendezvous/identity.pem \
    /var/backups/hsync-rendezvous/identity.pem
```

Restoring it before a start keeps the fingerprint:

```bash
sudo cp /var/backups/hsync-rendezvous/identity.pem \
    /var/lib/hsync-rendezvous/identity.pem
sudo chown --reference=/var/lib/hsync-rendezvous \
    /var/lib/hsync-rendezvous/identity.pem
sudo chmod 0600 /var/lib/hsync-rendezvous/identity.pem
sudo systemctl start hsync-rendezvous.service
```

## Rotate the identity

Rotation is explicit and needs a restart: a running node does not reload its
identity. Run as root, the command hands the new file to the owner of the
identity's directory, so the service can still read it. It keeps the existing
DNS/IP names and adds any `--public-host` you pass:

```bash
sudo hsync-rendezvous identity rotate \
    --identity /var/lib/hsync-rendezvous/identity.pem
sudo systemctl restart hsync-rendezvous.service
hsync trust rendezvous-server fingerprint RENDEZVOUS_HOST:443
```

During the rotation window give clients **both** fingerprints
(`--rendezvous-server-fingerprint` is repeatable, up to two pins), then move
them to the new one. The last command shows the certificate clients actually
receive; `identity show` only reads the file on disk. A node started with
`--ephemeral` changes fingerprint at every restart: do not pin it.

## Upgrade

```bash
curl -fLO "https://github.com/albertsdk/hsync-rendezvous/releases/latest/download/hsync-rendezvous-amd64.deb"
sudo dpkg -i hsync-rendezvous-amd64.deb
systemctl is-enabled hsync-rendezvous.service
systemctl is-active hsync-rendezvous.service
```

An upgrade stops the node, replaces it and starts it again if it was enabled;
it never changes whether the unit is enabled. The identity survives, so the
fingerprint does not change: confirm with the probe above.

## What the unit protects

| Directive | Effect |
|---|---|
| `Type=notify` + `WatchdogSec=` | Up only once the listeners are bound; a wedged event loop is restarted. |
| `Restart=on-failure`, `RestartSec=`, `StartLimit*` | A crash restarts the node; a crash loop stops at the start limit and stays `failed`. |
| `TimeoutStopSec=` | Bounds shutdown before SIGKILL. |
| `MemoryMax=`, `TasksMax=`, `LimitNOFILE=` | Keeps a runaway node inside its cgroup. `MemoryMax=` is also the capacity knob: the node sizes its peer/connection ceilings from it (see the `limits` line in the startup banner). |
| `DynamicUser=`, `CapabilityBoundingSet=` | An unprivileged, transient user that holds only `CAP_NET_BIND_SERVICE`. |
| `LoadCredential=` | The group keys are read once at startup from a descriptor. |
