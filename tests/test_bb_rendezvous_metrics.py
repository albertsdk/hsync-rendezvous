"""Black-box metrics: the loopback ``/metrics`` endpoint and its aggregates.

Every scenario drives the real binary through its public surfaces only — the CLI
and the HTTP endpoint — and asserts that the numbers reported match what the wire
actually produced. The endpoint is loopback-only and bearer-authenticated, so an
unauthenticated ``200`` anywhere here is a defect, and the exposition must never
carry peer identity (the node is no-log).
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

import pytest
from harness import (
    RdvClient,
    exhaust_query_budget,
    free_duplex_port,
    free_tcp_port,
    random_cid,
    register_frame,
    run_cli,
    scrape_metrics,
)

TOKEN = "bb" * 32


def _scrape(port: int, token: str | None) -> tuple[int, str]:
    """One GET /metrics; returns the status and the body (headers are not used)."""
    status, _headers, body = scrape_metrics(port, token)
    return status, body


def _value(body: str, metric: str) -> float:
    """The single sample value of ``metric`` (asserts it is present exactly once)."""
    matches = re.findall(rf"^{re.escape(metric)} ([0-9.]+)$", body, re.MULTILINE)
    assert len(matches) == 1, f"{metric} not reported once: {matches}"
    return float(matches[0])


def _labelled_value(body: str, metric: str, label: str, value: str) -> float:
    """The sample value of one ``metric{label="value"}`` series (exactly one)."""
    sample = f'{metric}{{{label}="{value}"}}'
    matches = re.findall(rf"^{re.escape(sample)} ([0-9.]+)$", body, re.MULTILINE)
    assert len(matches) == 1, f"{sample} not reported once: {matches}"
    return float(matches[0])


def _start_with_metrics(rendezvous_factory, tmp_path: Path):
    """A node whose metrics endpoint reads its token from a file (the env form)."""
    token_file = tmp_path / "metrics-token"
    token_file.write_text(TOKEN + "\n", encoding="utf-8")
    metrics_port = free_tcp_port()
    handle = rendezvous_factory(
        env_extra={
            "HSYNC_RENDEZVOUS_METRICS_PORT": str(metrics_port),
            "HSYNC_RENDEZVOUS_METRICS_TOKEN_FILE": str(token_file),
        }
    )
    assert "127.0.0.1:" in handle.stdout_text(), handle.stdout_text()
    return handle, metrics_port


def test_the_endpoint_requires_the_bearer_token(rendezvous_factory, tmp_path: Path) -> None:
    # Given: a node with the metrics endpoint enabled
    _, metrics_port = _start_with_metrics(rendezvous_factory, tmp_path)
    # Then: without a token the endpoint refuses, with it serves Prometheus text
    status, body = _scrape(metrics_port, None)
    assert status == 401
    assert "hsync_rendezvous_" not in body

    status, body = _scrape(metrics_port, "wrong-token")
    assert status == 401

    status, body = _scrape(metrics_port, TOKEN)
    assert status == 200
    assert "# TYPE hsync_rendezvous_peers_current gauge" in body


@pytest.mark.asyncio
async def test_registered_peers_move_the_level_and_the_peak(
    rendezvous_factory, tmp_path, bucket, rng
) -> None:
    # Given: a node with metrics and three registered peers
    handle, metrics_port = _start_with_metrics(rendezvous_factory, tmp_path)
    cids = [random_cid(rng) for _ in range(3)]
    async with RdvClient(handle.port) as client:
        for cid in cids:
            ack = await client.exchange(register_frame(cid, bucket))
            assert ack["type"] == "ack"

    # Then: the level and the peak report the registered population
    status, body = await asyncio.to_thread(_scrape, metrics_port, TOKEN)
    assert status == 200
    assert _value(body, "hsync_rendezvous_peers_current") == 3
    assert _value(body, "hsync_rendezvous_peers_peak") >= 3
    assert _value(body, "hsync_rendezvous_peers_updates_total") == 3


@pytest.mark.asyncio
async def test_concurrent_connections_raise_the_connection_peak(
    rendezvous_factory, tmp_path: Path
) -> None:
    # Given: a node with metrics and three simultaneous QUIC connections
    handle, metrics_port = _start_with_metrics(rendezvous_factory, tmp_path)
    async with RdvClient(handle.port), RdvClient(handle.port), RdvClient(handle.port):
        # Then: the live level and the peak both see the three connections
        status, body = await asyncio.to_thread(_scrape, metrics_port, TOKEN)
        assert status == 200
        assert _value(body, 'hsync_rendezvous_connections_current{transport="quic"}') >= 3
        assert _value(body, 'hsync_rendezvous_connections_peak{transport="quic"}') >= 3


@pytest.mark.asyncio
async def test_the_stats_file_is_written_periodically(
    rendezvous_factory, tmp_path: Path, bucket, rng
) -> None:
    # Given: a node publishing its aggregates to a Prometheus text file
    stats_file = tmp_path / "stats.prom"
    handle = rendezvous_factory(
        env_extra={
            "HSYNC_RENDEZVOUS_STATS_FILE": str(stats_file),
            "HSYNC_RENDEZVOUS_STATS_INTERVAL": "1",
        }
    )
    async with RdvClient(handle.port) as client:
        await client.exchange(register_frame(random_cid(rng), bucket))

    # Then: the file appears with the exposition the endpoint serves
    for _ in range(50):
        if stats_file.exists():
            break
        await asyncio.sleep(0.1)
    body = stats_file.read_text(encoding="utf-8")
    assert "# TYPE hsync_rendezvous_peers_current gauge" in body
    assert _value(body, "hsync_rendezvous_peers_current") >= 1


@pytest.mark.asyncio
async def test_the_exposition_never_carries_peer_identity(
    rendezvous_factory, tmp_path: Path, bucket, rng
) -> None:
    # Given: a registered peer whose identity the node knows
    handle, metrics_port = _start_with_metrics(rendezvous_factory, tmp_path)
    cid = random_cid(rng)
    async with RdvClient(handle.port) as client:
        await client.exchange(register_frame(cid, bucket))

    # Then: neither the CID nor the source address reaches the exposition
    status, body = await asyncio.to_thread(_scrape, metrics_port, TOKEN)
    assert status == 200
    assert cid not in body
    assert "127.0.0.1" not in body
    assert bucket not in body


def test_an_unknown_path_is_not_found(rendezvous_factory, tmp_path: Path) -> None:
    # Given: a node with the metrics endpoint enabled
    _, metrics_port = _start_with_metrics(rendezvous_factory, tmp_path)
    # When: an authenticated request targets a path other than /metrics
    status, headers, _ = scrape_metrics(metrics_port, TOKEN, path="/other")
    # Then: it is refused as not found (no other route is exposed)
    assert status == 404
    assert headers.get("Content-Type", "").startswith("text/plain")


def test_a_non_read_method_is_not_allowed(rendezvous_factory, tmp_path: Path) -> None:
    # Given: a node with the metrics endpoint enabled
    _, metrics_port = _start_with_metrics(rendezvous_factory, tmp_path)
    # When: an authenticated POST targets /metrics
    status, headers, _ = scrape_metrics(metrics_port, TOKEN, method="POST")
    # Then: it is refused and the allowed methods are advertised
    assert status == 405
    assert headers.get("Allow") == "GET, HEAD"


def test_head_returns_headers_without_a_body(rendezvous_factory, tmp_path: Path) -> None:
    # Given: a node with the metrics endpoint enabled
    _, metrics_port = _start_with_metrics(rendezvous_factory, tmp_path)
    # When: an authenticated HEAD targets /metrics
    status, headers, body = scrape_metrics(metrics_port, TOKEN, method="HEAD")
    # Then: the status/metadata match GET but no body is written
    assert status == 200
    assert headers.get("Content-Type", "").startswith("text/plain")
    assert body == ""


def test_a_missing_metrics_token_file_fails_fast(tmp_path: Path) -> None:
    # Given: a node asked to serve metrics with a token file that does not exist
    result = run_cli(
        [
            "run",
            "--ephemeral",
            "--listen-port",
            str(free_tcp_port()),
            "--metrics-port",
            str(free_tcp_port()),
            "--metrics-token-file",
            str(tmp_path / "absent-token"),
        ]
    )
    # Then: it exits with the configuration-error code and no traceback
    assert result.returncode == 2
    assert "Traceback" not in result.stderr


@pytest.mark.asyncio
async def test_refusals_limit_hits_and_silent_drops_are_reported_by_reason(
    rendezvous_factory, tmp_path: Path, bucket, rng
) -> None:
    """The counters name what happened, and they never carry a peer identity.

    A rate-limited client is visible on the wire, a malformed frame is dropped
    silently: both are reported here, because an operator needs to tell a limit
    that clips legitimate traffic (``limit_hits``) from a client that sees a
    refusal (``refusals``) and from garbage the node discarded (``drops``).
    """
    handle, metrics_port = _start_with_metrics(rendezvous_factory, tmp_path)
    cid = random_cid(rng)
    async with RdvClient(handle.port) as client:
        await client.exchange(register_frame(cid, bucket))
        # Drain the query budget until the (IP, bucket) limiter refuses...
        refused = await exhaust_query_budget(client, bucket)
        assert refused["error"] == "rate_limited"
        # ...and send one malformed frame, which is dropped without a reply.
        await client.send_raw(b"{oops\n")

    status, body = await asyncio.to_thread(_scrape, metrics_port, TOKEN)
    assert status == 200
    assert _labelled_value(body, "hsync_rendezvous_refusals_total", "reason", "rate_limited") >= 1
    assert _labelled_value(body, "hsync_rendezvous_limit_hits_total", "limiter", "query_pair") >= 1
    assert _labelled_value(body, "hsync_rendezvous_drops_total", "reason", "invalid_frame") >= 1
    # The label sets are closed: a series that was never hit is still exposed.
    assert _labelled_value(body, "hsync_rendezvous_refusals_total", "reason", "token_required") == 0
    assert (
        _labelled_value(body, "hsync_rendezvous_limit_hits_total", "limiter", "relay_listen_pair")
        == 0
    )
    assert cid not in body and bucket not in body


def test_the_token_can_be_provisioned_through_a_descriptor(rendezvous_factory) -> None:
    # Given: a node whose metrics token arrives on a pipe
    metrics_port = free_tcp_port()
    handle = rendezvous_factory(
        metrics_token_via_fd=TOKEN,
        env_extra={"HSYNC_RENDEZVOUS_METRICS_PORT": str(metrics_port)},
    )

    # When: the endpoint is scraped with and without that token
    anonymous_status, _ = _scrape(metrics_port, None)
    authed_status, body = _scrape(metrics_port, TOKEN)

    # Then: the descriptor-provisioned secret is enforced like the file form
    assert anonymous_status == 401
    assert authed_status == 200
    assert "# TYPE hsync_rendezvous_peers_current gauge" in body

    # And: it never reaches the command line, where any local user can read it
    cmdline = Path(f"/proc/{handle.proc.pid}/cmdline")
    if cmdline.exists():
        assert TOKEN.encode() not in cmdline.read_bytes()


def test_a_non_loopback_metrics_host_fails_fast(tmp_path: Path) -> None:
    # Given: a token and a metrics port, but a public bind address
    token_file = tmp_path / "metrics-token"
    token_file.write_text(TOKEN + "\n", encoding="utf-8")

    # When: the operator asks the plain-HTTP endpoint to serve on every interface
    result = run_cli(
        [
            "run",
            "--ephemeral",
            "--listen-port",
            str(free_duplex_port()),
            "--metrics-port",
            str(free_tcp_port()),
            "--metrics-token-file",
            str(token_file),
            "--metrics-host",
            "0.0.0.0",
        ]
    )

    # Then: the node refuses to start instead of publishing metrics in clear
    assert result.returncode == 2
    assert "not a loopback address" in result.stderr
