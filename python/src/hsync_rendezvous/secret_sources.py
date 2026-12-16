# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""Startup secret sources: the group keys and the metrics bearer token.

Both secrets enter the process once, at startup, from a file descriptor or an
operator-managed file, with one transport policy: stdout/stderr refused,
symlinks and non-regular files refused, reads bounded in size and (on POSIX)
in time. The strength rules stay with each secret.
"""

from __future__ import annotations

import os
import select
import stat
import time
from pathlib import Path

from hsync_common.path_validation import is_valid_bucket_name
from hsync_common.protocol.rdv_tokens import MIN_GROUP_KEY_CHARS, validate_group_key
from pydantic import SecretStr

from hsync_rendezvous.core.diagnostics import warn_event
from hsync_rendezvous.core.handler import RendezvousConfigError

# Cap for the group-keys FD payload: anything bigger means the descriptor was
# misrouted (or is stuck open).
KEYS_FD_MAX_BYTES = 1 << 20
# Bounded wall-clock budget for reading that payload. Keys are a handful of
# short lines followed by EOF, so a descriptor that stays open without ever
# returning EOF (a pipe held open, a misrouted device) must fail fast instead of
# hanging startup. POSIX enforces it with select(); Windows only gets the byte
# cap above (select() does not cover pipes/files there).
KEYS_FD_READ_TIMEOUT_SECONDS = 5.0


def _resolve_secret(
    fd: int | None,
    file: str | None,
    *,
    what: str,
    fd_flag: str,
    file_flag: str,
    fd_source: str,
) -> tuple[str, str] | None:
    """Resolve one startup secret from a descriptor or an operator-managed file.

    ``fd`` and ``file`` are mutually exclusive, and both are then read with the
    same transport policy: stdout/stderr rejection, symlink and non-file
    refusal, bounded read. Returns ``(raw_text, source_label)``, or ``None``
    when no source is supplied at all. ``what`` names the secret in every
    message and ``fd_flag``/``file_flag`` the flags in the rejection messages.
    """
    if fd is not None and file is not None:
        raise RendezvousConfigError(f"{fd_flag} and {file_flag} are mutually exclusive")
    if file is not None:
        return _read_secret_file(file, what=what), f"file {file}"
    if fd is None or fd < 0:
        return None
    _reject_std_secret_fd(fd, what=what, example=fd_flag)
    return _read_fd(fd, source=fd_source, what=what), fd_source


def load_keys(keys_fd: int | None, keys_file: str | None = None) -> dict[str, SecretStr]:
    """Load 'bucket=<hex-key>' lines from a descriptor or an operator file.

    ``--keys-fd`` is the preferred source on POSIX service managers: the key
    payload never has a path inside the sandbox that the process could reopen.
    ``--keys-file`` is the portable alternative (a Windows service cannot
    inherit an arbitrary descriptor): the file is read once at startup and
    never written. With neither, the node runs open (no group keys).
    """
    resolved = _resolve_secret(
        keys_fd,
        keys_file,
        what="group keys",
        fd_flag="--keys-fd",
        file_flag="--keys-file",
        fd_source="--keys-fd",
    )
    if resolved is None:
        return {}
    return parse_keys(resolved[0])


def _reject_std_secret_fd(fd: int, *, what: str, example: str) -> None:
    """Refuse stdout/stderr as a secret source (a misrouted descriptor)."""
    if fd in (1, 2):
        raise RendezvousConfigError(
            f"refusing to read {what} from fd {fd} (stdout/stderr); "
            f"pass the descriptor of the actual secret file (e.g. {example})"
        )


def _read_secret_file(path: str, *, what: str) -> str:
    """Read an operator-managed secret file once (symlink and non-files refused).

    ``what`` names the secret in the messages ("group keys", "the metrics
    token"); the transport policy is shared and the strength rules stay with the
    caller, so both secrets are read with the same guarantees.
    """
    target = Path(path)
    if target.is_symlink():
        raise RendezvousConfigError(f"refusing to read {what} from symlink {path}")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(target, flags)
    except OSError as exc:
        raise RendezvousConfigError(f"cannot open {what} file {path}: {exc.strerror}") from exc
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise RendezvousConfigError(f"{what} source {path} is not a regular file")
        mode = stat.S_IMODE(info.st_mode)
        if mode & 0o037:
            # Group-write/execute or any world access is a real secret-handling
            # defect; 0640 (group read) is accepted for service accounts. The
            # file is the operator's (not peer data): warn on the always-on
            # channel and keep serving instead of refusing a working deployment.
            warn_event(
                f"{what} file permissions are too open",
                path=str(path),
                reason=f"mode {oct(mode)}; restrict it to 0600 or 0640",
            )
        return _read_fd(fd, source=f"file {path}", what=what)
    finally:
        os.close(fd)


def read_metrics_token(token_fd: int | None, token_file: str | None) -> str:
    """Read the single-line metrics bearer token from its descriptor or file."""
    resolved = _resolve_secret(
        token_fd,
        token_file,
        what="the metrics token",
        fd_flag="--metrics-token-fd",
        file_flag="--metrics-token-file",
        fd_source="--metrics-token-fd",
    )
    if resolved is None:
        raise RendezvousConfigError(
            "the metrics endpoint requires a bearer token: pass --metrics-token-fd "
            "(a systemd credential) or --metrics-token-file"
        )
    raw, source = resolved
    lines = [line.strip() for line in raw.splitlines() if line.strip()]
    if len(lines) != 1:
        raise RendezvousConfigError(f"{source} must hold exactly one line: the bearer token")
    token = lines[0]
    if len(token) < MIN_GROUP_KEY_CHARS:
        # The token is the endpoint's only authorization, so it keeps the same
        # strength floor as a group key: it is the only entropy behind it.
        raise RendezvousConfigError(
            f"the metrics token must be at least {MIN_GROUP_KEY_CHARS} characters "
            f"(got {len(token)}); mint one with: openssl rand -hex 32"
        )
    return token


def parse_keys(raw: str) -> dict[str, SecretStr]:
    """Parse 'bucket=<hex-key>' lines (comments and blank lines ignored).

    Both halves are validated with their SSOT: the bucket name must be a
    canonical HSYNC bucket (otherwise the key could never authorize a wire
    frame) and the key must meet :func:`validate_group_key`'s strength floor
    (it is the bucket token's only entropy). A bucket may appear only once, and a
    malformed line is a configuration error rather than a silent skip.
    """
    keys: dict[str, SecretStr] = {}
    for line_number, raw_line in enumerate(raw.splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        bucket, _, key = line.partition("=")
        bucket = bucket.strip()
        key = key.strip()
        if not bucket or not key:
            raise RendezvousConfigError(
                f"malformed group key line {line_number}: expected 'bucket=<hex-key>'"
            )
        if not is_valid_bucket_name(bucket):
            raise RendezvousConfigError(
                f"invalid bucket name {bucket!r} on line {line_number} "
                "(a canonical HSYNC bucket name is required)"
            )
        try:
            validate_group_key(key)
        except ValueError as exc:
            raise RendezvousConfigError(f"{exc} (line {line_number})") from exc
        if bucket in keys:
            raise RendezvousConfigError(
                f"duplicate group key for bucket {bucket!r} (line {line_number})"
            )
        keys[bucket] = SecretStr(key)
    return keys


def _read_fd(fd: int, *, source: str, what: str) -> str:
    """Read all bytes from an integer file descriptor, bounded in size and time.

    The total payload is bounded (a secret is finitely many short lines) and,
    on POSIX, the wait is bounded in time too: a descriptor that never returns
    EOF (a misrouted stdin, a pipe held open) fails fast instead of stalling
    startup or growing without bound. On Windows ``select`` does not cover
    pipes/files, so there only the byte cap applies. ``source`` labels the
    descriptor in the messages, ``what`` names the secret.
    """
    chunks: list[bytes] = []
    total = 0
    deadline = time.monotonic() + KEYS_FD_READ_TIMEOUT_SECONDS
    while True:
        if not _fd_readable_before(fd, deadline):
            raise RendezvousConfigError(
                f"{what} not received within {KEYS_FD_READ_TIMEOUT_SECONDS:g}s on {source}: "
                "the descriptor must present whole, short lines and then EOF"
            )
        chunk = os.read(fd, 4096)
        if not chunk:
            break
        total += len(chunk)
        if total > KEYS_FD_MAX_BYTES:
            raise RendezvousConfigError(
                f"{what} payload exceeded {KEYS_FD_MAX_BYTES} bytes on {source}: "
                "the descriptor must present whole, short lines and EOF"
            )
        chunks.append(chunk)
    try:
        return b"".join(chunks).decode("utf-8")
    except UnicodeDecodeError as exc:
        # A mangled secret byte would silently change the derived value, so a
        # non-UTF-8 source is a configuration error instead of substituted text.
        raise RendezvousConfigError(f"{what} on {source} are not valid UTF-8") from exc


def _fd_readable_before(fd: int, deadline: float) -> bool:
    """Whether ``fd`` reports readable before ``deadline`` (best effort).

    A selectable descriptor (a pipe, a socket, a regular file on POSIX) is waited
    on with ``select``; a timeout returns ``False``. On Windows, and for any
    descriptor ``select`` cannot cover, it reports ready so the byte cap — not a
    timer — bounds the read.
    """
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return False
    if os.name == "nt":
        return True
    try:
        readable, _, _ = select.select([fd], [], [], remaining)
    except (OSError, ValueError):
        return True
    return bool(readable)
