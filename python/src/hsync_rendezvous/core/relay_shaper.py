"""Relay byte-rate shaping: a hard aggregate cap with a fair share per source.

Every forwarded chunk is *reserved* before it is written (GCRA, the virtual
scheduling form of a token bucket): the reservation is always recorded, so a
chunk that has to wait is still paid for and concurrent sessions queue behind
each other instead of each sleeping and then sending for free. A refusal-style
bucket (consume only when the tokens are there) cannot shape a pump that
forwards every chunk after waiting.

Two schedules are reserved per chunk: the node-wide one at the configured
rate, and the dialer source's one at that rate divided by the number of sources
currently pumping. One source alone gets the whole rate; once others pump, a
source with many sessions gets no more than one with a single session. RAM
only: a source's schedule is forgotten when its last session closes.
"""

from __future__ import annotations

import time
from dataclasses import dataclass

__all__ = ["RelayShaper"]


@dataclass(slots=True)
class _Schedule:
    """GCRA state: the theoretical instant the next byte may leave."""

    tat: float = 0.0

    def reserve(self, size: int, rate: float, burst: float, now: float) -> float:
        """Book ``size`` bytes at ``rate``; return the seconds to wait first."""
        self.tat = max(self.tat, now) + size / rate
        return max(0.0, self.tat - now - burst)


@dataclass(slots=True)
class _Source:
    sessions: int
    schedule: _Schedule


class RelayShaper:
    """Aggregate relay rate cap with a per-source fair share (``rate`` in B/s).

    ``burst`` is the tolerance in seconds of traffic either schedule may run
    ahead of its rate (one second, as the previous shared bucket allowed).
    """

    def __init__(self, rate: float, *, burst: float = 1.0) -> None:
        if rate <= 0:
            raise ValueError("rate must be positive")
        self._rate = rate
        self._burst = burst
        self._node = _Schedule()
        self._sources: dict[str, _Source] = {}

    def open(self, source: str) -> None:
        """Count one pumping session for ``source``."""
        entry = self._sources.get(source)
        if entry is None:
            self._sources[source] = _Source(sessions=1, schedule=_Schedule())
        else:
            entry.sessions += 1

    def close(self, source: str) -> None:
        """Release one pumping session of ``source`` (forgotten at zero)."""
        entry = self._sources.get(source)
        if entry is None:
            return
        entry.sessions -= 1
        if entry.sessions <= 0:
            del self._sources[source]

    @property
    def active_sources(self) -> int:
        """Sources with at least one pumping session."""
        return len(self._sources)

    def charge(self, source: str, size: int, now: float | None = None) -> float:
        """Reserve ``size`` bytes for ``source``; return the seconds to wait."""
        now = time.monotonic() if now is None else now
        wait = self._node.reserve(size, self._rate, self._burst, now)
        entry = self._sources.get(source)
        if entry is not None:
            share = self._rate / len(self._sources)
            wait = max(wait, entry.schedule.reserve(size, share, self._burst, now))
        return wait
