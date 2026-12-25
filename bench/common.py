"""Helpers shared by the rendezvous benchmarks (L1/L2/L3), stdlib only.

The measurement core is :mod:`measurement`, a mirror of the canonical copy in
``hsync-common/bench``; the benchmark scripts import it through this module.
Frame builders live in ``tests/harness.py`` (single source, language-neutral).
This module never imports ``hsync_rendezvous``.
"""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

from measurement import (
    ALPHABET,
    BenchResult,
    add_json_out,
    make_cid,
    make_cids,
    maybe_write_json,
    measure,
    percentile,
    print_table,
)

__all__ = [
    "ALPHABET",
    "BenchResult",
    "add_json_out",
    "cpu_percent",
    "format_cpu",
    "make_cid",
    "make_cids",
    "maybe_write_json",
    "measure",
    "percentile",
    "print_table",
    "proc_cpu_seconds",
    "timed_query",
]


async def timed_query(
    client: Any, frame: dict, *, timeout: float = 10.0, require_no_error: bool = True
) -> float:
    """Time one ``query`` round-trip on an established client, in seconds.

    ``client`` is a ``tests/harness.py`` ``RdvClient`` (duck-typed to keep this
    module free of the harness import). Raises ``RuntimeError`` when the reply
    is not a ``response`` frame, or — when ``require_no_error`` — when the node
    answered an error: timing a rate-limited reply would not measure the query
    path. Single source for the query round-trip the L2/L5 benchmarks share.
    """
    start = time.perf_counter()
    reply = await client.exchange(frame, timeout=timeout)
    elapsed = time.perf_counter() - start
    if reply.get("type") != "response":
        raise RuntimeError("unexpected reply frame")
    if require_no_error and reply.get("error") is not None:
        raise RuntimeError(f"query refused: {reply.get('error')}")
    return elapsed


# --------------------------------------------------------------------------- #
# Node process sampling (Linux /proc) — CPU and RSS of the spawned rendezvous
# --------------------------------------------------------------------------- #

try:
    _CLK_TCK: float = float(os.sysconf("SC_CLK_TCK"))  # type: ignore[attr-defined]
except (AttributeError, OSError, ValueError):  # pragma: no cover - non-Unix
    _CLK_TCK = 100.0


def proc_cpu_seconds(pid: int) -> float | None:
    """Total CPU seconds (user+system) consumed by ``pid``, or ``None``.

    Read from ``/proc/<pid>/stat``; ``None`` when the file is unavailable
    (non-Linux hosts). ``comm`` (field 2) may contain spaces/parens, so parsing
    resumes after the last ``)``: ``utime``/``stime`` are then fields 14/15, i.e.
    indexes 11/12 of the post-comm tokens.
    """
    try:
        stat = (Path("/proc") / str(pid) / "stat").read_text(encoding="utf-8")
    except OSError:
        return None
    tokens = stat.rsplit(")", 1)[-1].split()
    if len(tokens) < 13:
        return None
    return (int(tokens[11]) + int(tokens[12])) / _CLK_TCK


def cpu_percent(
    cpu_before: float | None, cpu_after: float | None, wall_seconds: float
) -> float | None:
    """CPU busy fraction as % of ONE core over ``wall_seconds`` (``None`` if unknown)."""
    if cpu_before is None or cpu_after is None or wall_seconds <= 0:
        return None
    return max(0.0, (cpu_after - cpu_before) / wall_seconds) * 100.0


def format_cpu(pct: float | None) -> str:
    """Render a CPU percentage (``'n/a'`` when ``None``)."""
    return "n/a" if pct is None else f"{pct:.0f}%"
