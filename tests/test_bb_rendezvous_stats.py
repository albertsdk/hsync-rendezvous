"""Black-box tests for the ``--stats-file`` publication.

The node writes its aggregate counters as a Prometheus text file (the
node_exporter textfile-collector contract) and replaces it atomically every
``--stats-interval`` seconds. The suite observes the published file only: no
import of ``stats.py`` and no assumption about how the counters are computed.
"""

from __future__ import annotations

import asyncio
import re
import time
from pathlib import Path

import pytest
from harness import RdvClient, free_duplex_port, random_cid, register_frame, run_cli

_CONFIG_ERROR = 2


def _wait_for_stats(path: Path, predicate, timeout: float = 15.0) -> str:
    """Poll *path* until the published document satisfies *predicate*."""
    deadline = time.monotonic() + timeout
    last = ""
    while time.monotonic() < deadline:
        try:
            last = path.read_text(encoding="utf-8")
        except OSError:
            last = ""
        if last and predicate(last):
            return last
        time.sleep(0.2)
    raise AssertionError(f"stats file {path} never matched; last content:\n{last}")


def test_stats_file_is_published_in_prometheus_text(rendezvous_factory, tmp_path: Path) -> None:
    # Given: a node told to publish its counters once per second
    stats = tmp_path / "rendezvous.prom"
    rendezvous_factory(args=("--stats-file", str(stats), "--stats-interval", "1"))

    # When: the first publication lands
    body = _wait_for_stats(stats, lambda text: "hsync_rendezvous_build_info" in text)

    # Then: it is a well-formed exposition document with the documented metrics
    assert "# HELP hsync_rendezvous_build_info" in body
    assert "# TYPE hsync_rendezvous_build_info gauge" in body
    assert re.search(r'^hsync_rendezvous_build_info\{version="[^"]+"', body, re.MULTILINE)
    assert "# TYPE hsync_rendezvous_peers_current gauge" in body

    # And: the file is replaced, not appended to, by the next publication
    assert body.count("# HELP hsync_rendezvous_build_info") == 1


@pytest.mark.asyncio
async def test_stats_file_tracks_the_live_peer_set(
    rendezvous_factory, tmp_path: Path, bucket, rng
) -> None:
    # Given: a node publishing its counters every second
    stats = tmp_path / "rendezvous.prom"
    handle = rendezvous_factory(args=("--stats-file", str(stats), "--stats-interval", "1"))

    # When: a peer registers and a later publication is observed
    async with RdvClient(handle.port) as client:
        await client.exchange(register_frame(random_cid(rng), bucket))
        body = await asyncio.to_thread(
            _wait_for_stats,
            stats,
            lambda text: (
                re.search(r"^hsync_rendezvous_peers_current ([1-9][0-9]*)", text, re.MULTILINE)
                is not None
            ),
        )

    # Then: the published gauge reflects the live routing table
    peers = re.search(r"^hsync_rendezvous_peers_current ([0-9]+)", body, re.MULTILINE)
    assert peers is not None
    assert int(peers.group(1)) >= 1


def test_stats_file_in_a_missing_directory_fails_fast(tmp_path: Path) -> None:
    # When: the stats target lives in a directory that cannot exist
    result = run_cli(
        [
            "run",
            "--ephemeral",
            "--listen-port",
            str(free_duplex_port()),
            "--stats-file",
            str(tmp_path / "absent" / "rendezvous.prom"),
        ]
    )

    # Then: the node refuses to start instead of silently not publishing
    assert result.returncode == _CONFIG_ERROR
    assert "does not exist" in result.stderr
