"""Black-box tests for the file-based group-key source (``--keys-file``).

The portable alternative to a passed descriptor: the node reads ``bucket=<key>``
lines once at startup and never writes the file. Only public surfaces are used
here — the CLI, the exit codes, the ``rdv/1`` ack and the always-on warning
channel on stderr.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from harness import (
    RdvClient,
    free_duplex_port,
    node_bucket_token,
    query_frame,
    random_cid,
    register_frame,
    run_cli,
)

_CONFIG_ERROR = 2


def _keys_file(tmp_path: Path, lines: str, mode: int = 0o600) -> Path:
    """A group-keys file with an explicit mode (the umask must not decide it)."""
    path = tmp_path / "group-keys"
    path.write_text(lines, encoding="utf-8")
    os.chmod(path, mode)
    return path


@pytest.mark.asyncio
async def test_group_key_from_file_authenticates_a_protected_bucket(
    rendezvous_factory, tmp_path: Path, bucket, group_key, rng
) -> None:
    # Given: a node whose only key source is a file holding the bucket's key
    path = _keys_file(tmp_path, f"{bucket}={group_key}\n")
    handle = rendezvous_factory(protected=[bucket], args=("--keys-file", str(path)))
    token = await node_bucket_token(handle.port, group_key.encode("utf-8"), bucket)
    cid = random_cid(rng)

    # When: a peer registers and queries with the token derived from that key
    async with RdvClient(handle.port) as client:
        ack = await client.exchange(register_frame(cid, bucket, token=token))
        response = await client.exchange(query_frame(bucket, token=token))

    # Then: the file source authorises exactly like the descriptor source
    assert ack["type"] == "ack"
    assert response["error"] is None
    assert [peer["cid"] for peer in response["peers"]] == [cid]


@pytest.mark.asyncio
async def test_anonymous_query_stays_refused_with_the_file_source(
    rendezvous_factory, tmp_path: Path, bucket, group_key
) -> None:
    # Given: a protected bucket whose key comes from a file
    path = _keys_file(tmp_path, f"{bucket}={group_key}\n")
    handle = rendezvous_factory(protected=[bucket], args=("--keys-file", str(path)))

    # When: an anonymous query arrives
    async with RdvClient(handle.port) as client:
        response = await client.exchange(query_frame(bucket))

    # Then: the uniform refusal is unchanged by the key source
    assert response["error"] == "token_required"
    assert response["peers"] == []


def test_missing_keys_file_fails_fast(tmp_path: Path) -> None:
    # When: --keys-file points at a path that does not exist
    result = run_cli(
        [
            "run",
            "--ephemeral",
            "--listen-port",
            str(free_duplex_port()),
            "--keys-file",
            str(tmp_path / "absent"),
        ]
    )

    # Then: the node refuses to start instead of serving an unprotected bucket
    assert result.returncode == _CONFIG_ERROR
    assert "group keys file" in result.stderr


def test_symlinked_keys_file_is_refused(tmp_path: Path, bucket, group_key) -> None:
    # Given: a valid keys file reachable only through a symlink
    real = _keys_file(tmp_path, f"{bucket}={group_key}\n")
    link = tmp_path / "group-keys-link"
    link.symlink_to(real)

    # When: the symlink is given as the key source
    result = run_cli(
        [
            "run",
            "--ephemeral",
            "--listen-port",
            str(free_duplex_port()),
            "--keys-file",
            str(link),
        ]
    )

    # Then: it is refused — the key source must be a regular file
    assert result.returncode == _CONFIG_ERROR
    assert "symlink" in result.stderr


def test_keys_file_and_keys_fd_are_mutually_exclusive(tmp_path: Path, bucket, group_key) -> None:
    # Given: both key sources at once
    path = _keys_file(tmp_path, f"{bucket}={group_key}\n")

    # When: the node is started with a descriptor and a file
    result = run_cli(
        [
            "run",
            "--ephemeral",
            "--listen-port",
            str(free_duplex_port()),
            "--keys-fd",
            "0",
            "--keys-file",
            str(path),
        ]
    )

    # Then: the ambiguity is a configuration error, not a silent pick
    assert result.returncode == _CONFIG_ERROR
    assert "mutually exclusive" in result.stderr


@pytest.mark.asyncio
async def test_world_readable_keys_file_warns_but_keeps_serving(
    rendezvous_factory, tmp_path: Path, bucket, group_key, rng
) -> None:
    # Given: a keys file any local user can read
    path = _keys_file(tmp_path, f"{bucket}={group_key}\n", mode=0o644)
    handle = rendezvous_factory(protected=[bucket], args=("--keys-file", str(path)))
    token = await node_bucket_token(handle.port, group_key.encode("utf-8"), bucket)

    # When: a peer authenticates and the node's warning channel is inspected
    async with RdvClient(handle.port) as client:
        ack = await client.exchange(register_frame(random_cid(rng), bucket, token=token))

    # Then: the exposure is reported without taking the node down
    assert ack["type"] == "ack"
    assert "permissions" in handle.stderr_text().lower()
