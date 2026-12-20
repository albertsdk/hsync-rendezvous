"""Relay byte-rate shaping: hard aggregate cap and per-source fair share."""

from __future__ import annotations

import heapq

import pytest

from hsync_rendezvous.core.relay_shaper import RelayShaper

CHUNK = 1000


def _simulate(shaper: RelayShaper, sessions: list[str], horizon: float) -> dict[str, int]:
    """Pump every session as fast as the shaper allows; bytes sent per source."""
    sent = dict.fromkeys(sessions, 0)
    for source in sessions:
        shaper.open(source)
    queue = [(0.0, index) for index in range(len(sessions))]
    while queue:
        now, index = heapq.heappop(queue)
        if now >= horizon:
            continue
        source = sessions[index]
        wait = shaper.charge(source, CHUNK, now=now)
        sent[source] += CHUNK
        heapq.heappush(queue, (now + wait, index))
    return sent


def test_concurrent_sessions_never_exceed_the_aggregate_rate() -> None:
    shaper = RelayShaper(10_000.0, burst=1.0)
    sent = _simulate(shaper, [f"10.0.0.{n}" for n in range(8)], horizon=10.0)
    # rate x (horizon + burst), plus the chunk each session books in flight.
    assert sum(sent.values()) <= 10_000 * 11 + 8 * CHUNK


def test_a_source_with_many_sessions_gets_no_more_than_a_single_session_source() -> None:
    shaper = RelayShaper(10_000.0, burst=1.0)
    sent = _simulate(shaper, ["10.0.0.1"] * 6 + ["10.0.0.2"], horizon=20.0)
    assert sent["10.0.0.2"] >= 0.45 * sum(sent.values())


def test_a_lone_source_gets_the_whole_rate() -> None:
    shaper = RelayShaper(10_000.0, burst=1.0)
    sent = _simulate(shaper, ["10.0.0.1"], horizon=10.0)
    assert sent["10.0.0.1"] >= 10_000 * 10


def test_a_waiting_chunk_is_still_paid_for() -> None:
    """A refusal-style bucket let a delayed chunk through for free."""
    shaper = RelayShaper(1000.0, burst=0.0)
    shaper.open("s")
    assert shaper.charge("s", 1000, now=0.0) == pytest.approx(1.0)
    assert shaper.charge("s", 1000, now=0.0) == pytest.approx(2.0)


def test_a_source_is_forgotten_with_its_last_session() -> None:
    shaper = RelayShaper(1000.0)
    shaper.open("s")
    shaper.open("s")
    shaper.close("s")
    assert shaper.active_sources == 1
    shaper.close("s")
    assert shaper.active_sources == 0
