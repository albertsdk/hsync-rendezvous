"""In-memory routing table for ``rdv/1`` — RAM only, no persistence.

Keyed by ``(cid, bucket, group)``; entries carry a TTL and are pruned by a
background sweep. Queries return a random sample (``K``). Nothing is ever
written to disk from this module.
"""

from __future__ import annotations

import os
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import TypeVar

from hsync_common.net import source_budget_key
from hsync_common.protocol.rendezvous import BucketProto, RdvRegister, SyncDirection

_T = TypeVar("_T")

__all__ = [
    "DEFAULT_SAMPLE_LIMIT",
    "DEFAULT_TTL",
    "PeerRecord",
    "RoutingTable",
]

# A peer's advertised candidate endpoint, kept wire-agnostic as a
# ``(proto, host, port)`` tuple. The record is the long-lived object (up to the
# host-derived ceiling); holding pydantic ``Endpoint`` models in it costs ~3x the
# tuple for data only needed at serialization time.
EndpointTuple = tuple[BucketProto, str, int]

# Peer sampling is part of the matchmaker's exposure surface: with the
# predictable MT19937 generator a heavy query loop could reconstruct state and
# steer future samples. Draws come straight from ``os.urandom`` through a
# batch buffer (one syscall per chunk instead of one per draw) with rejection
# sampling, so the matchmaking stays OS-random and a K-index sample costs a
# fraction of the per-draw syscall version.
_RANDOM_CHUNK_BYTES = 256

# Seconds (spec: client refresh every 30 s, prune every 15 s, TTL 60 s).
DEFAULT_TTL = 60.0
DEFAULT_SAMPLE_LIMIT = 20


@dataclass(slots=True)
class PeerRecord:
    """A single active peer in a bucket/group."""

    cid: str
    bucket: str
    group: str | None
    ip: str
    cert_fp: str
    version: str
    endpoints: tuple[EndpointTuple, ...] = ()
    connected: int = 0
    reachable: bool = True
    capacity: int = 0
    # Election advertisement relayed verbatim from ``register`` (defaults when
    # the peer advertised none). The node never interprets these values.
    server_ready: bool = False
    prefer_master: bool = False
    never_master: bool = False
    inbound: bool = False
    epoch: int = 0
    sync_direction: SyncDirection = "bidirectional"
    adv_mac: str | None = None
    expires_at: float = field(default_factory=lambda: time.monotonic() + DEFAULT_TTL)
    # Materialized wire projection, lazily built by ``wire.peer_fragment`` and kept
    # as pre-serialized JSON bytes rather than the pydantic ``RdvPeer`` model:
    # the bytes are exactly what the response embeds, so caching them both halves
    # the per-record footprint and removes the per-query model rebuild. Valid
    # until a field changes: register always creates a NEW PeerRecord, and a
    # refresh that changes ``connected`` invalidates this cache. Every other
    # field IS part of the projection (the endpoints, capacity, reachable, the
    # connected count and the election advertisement), so none of them may be
    # mutated in place without a fresh register (new PeerRecord) or a reset.
    wire: bytes | None = field(default=None, repr=False, compare=False)

    def touch(self, ttl: float = DEFAULT_TTL) -> None:
        self.expires_at = time.monotonic() + ttl

    @classmethod
    def from_register(
        cls,
        model: RdvRegister,
        *,
        peer_ip: str,
    ) -> PeerRecord:
        """Build a record from a validated ``register`` frame.

        ``peer_ip`` is the observed source address, kept for record ownership:
        creating, replacing or renewing a record is honoured only from the source
        network that registered it. Every other field is relayed verbatim from
        the frame (or its documented default). One projector keeps ``register``
        handling in sync with the model.
        """
        return cls(
            cid=model.cid,
            bucket=model.bucket,
            group=model.group,
            ip=peer_ip,
            cert_fp=model.cert_fp,
            version=model.version,
            endpoints=tuple((e.proto, e.host, e.port) for e in model.endpoints),
            connected=model.connected or 0,
            reachable=bool(model.endpoints),
            capacity=model.capacity,
            server_ready=model.server_ready,
            prefer_master=model.prefer_master,
            never_master=model.never_master,
            inbound=model.inbound,
            epoch=model.epoch,
            sync_direction=model.sync_direction,
            adv_mac=model.adv_mac,
        )


_CidKey = tuple[str, str, str | None]
# ``_by_cid`` maps ``(cid, bucket)`` to its keys: one key tuple in the common
# single-group case, a set only when a peer uses several groups of that bucket.
# A set per record would pay a full set allocation for the usual one-group entry.
_CidIndexEntry = _CidKey | set[_CidKey]
_CidIndex = dict[tuple[str, str], _CidIndexEntry]

_GroupKey = tuple[str, str | None]
# ``_by_group`` maps ``(bucket, group)`` to its keys: one key tuple for the
# common singleton group, a list only when a second peer joins. The list is
# maintained with a key -> position map for O(1) swap-removal.
_GroupEntry = _CidKey | list[_CidKey]
_GroupIndex = dict[_GroupKey, _GroupEntry]


def _group_len(entry: _GroupEntry | None) -> int:
    """Number of keys in one group entry (0 when absent)."""
    if entry is None:
        return 0
    return len(entry) if isinstance(entry, list) else 1


def _group_keys(entry: _GroupEntry) -> Sequence[_CidKey]:
    """The keys of one group entry as a sequence (no copy)."""
    return entry if isinstance(entry, list) else (entry,)


def _group_add(
    by_group: _GroupIndex,
    pos: dict[_CidKey, int],
    group_key: _GroupKey,
    key: _CidKey,
) -> None:
    """Add *key* to the group index, allocating a list only on a collision."""
    existing = by_group.get(group_key)
    if existing is None:
        by_group[group_key] = key
    elif isinstance(existing, list):
        pos[key] = len(existing)
        existing.append(key)
    else:
        # Promote the singleton to a real list; the first key starts at 0.
        pos[existing] = 0
        pos[key] = 1
        by_group[group_key] = [existing, key]


def _group_remove(
    by_group: _GroupIndex,
    pos: dict[_CidKey, int],
    group_key: _GroupKey,
    key: _CidKey,
) -> None:
    """Remove *key* from one group entry, collapsing a multi-key list to one key."""
    entry = by_group.get(group_key)
    if entry is None:
        return
    if not isinstance(entry, list):
        if entry == key:
            del by_group[group_key]
        return
    index = pos.pop(key)
    last = entry[-1]
    if index != len(entry) - 1:
        entry[index] = last
        pos[last] = index
    entry.pop()
    if len(entry) == 1:
        remaining = entry[0]
        by_group[group_key] = remaining
        pos.pop(remaining, None)


def _cid_add(by_cid: _CidIndex, key: _CidKey) -> None:
    """Add *key* to the CID index, allocating a set only on a real collision."""
    cid_key = (key[0], key[1])
    existing = by_cid.get(cid_key)
    if existing is None:
        by_cid[cid_key] = key
    elif isinstance(existing, set):
        existing.add(key)
    else:
        by_cid[cid_key] = {existing, key}


def _cid_keys(entry: _CidIndexEntry) -> set[_CidKey] | tuple[_CidKey, ...]:
    """The keys of one CID-index entry as an iterable (no copy)."""
    return entry if isinstance(entry, set) else (entry,)


def _cid_discard(by_cid: _CidIndex, key: _CidKey) -> None:
    """Drop *key* from the CID index, collapsing a two-key set back to one key.

    The index mirrors ``_records``, so *key* is present whenever this is called;
    a single-key entry therefore always empties.
    """
    cid_key = (key[0], key[1])
    entry = by_cid.get(cid_key)
    if entry is None:
        return
    if not isinstance(entry, set):
        by_cid.pop(cid_key, None)
        return
    entry.discard(key)
    if not entry:
        by_cid.pop(cid_key, None)
    elif len(entry) == 1:
        by_cid[cid_key] = next(iter(entry))


class RoutingTable:
    """In-memory registry of active peers (per ``rdv/1``), RAM only.

    Owned by the node's single asyncio event-loop thread: there is no lock, so a
    caller must never share one table across threads (the daemon does not).
    """

    def __init__(
        self,
        *,
        max_records: int | None = None,
        max_records_per_group: int | None = None,
        max_records_per_bucket: int | None = None,
        max_records_per_source: int | None = None,
    ) -> None:
        self._records: dict[tuple[str, str, str | None], PeerRecord] = {}
        self._by_group: _GroupIndex = {}
        # ``(cid, bucket) -> key`` for the usual single-group record; a set only
        # when the peer uses several groups of that bucket (see ``_cid_add``).
        self._by_cid: _CidIndex = {}
        self._pos: dict[tuple[str, str, str | None], int] = {}
        self._per_bucket: dict[str, int] = {}
        # Keyed by ``source_budget_key`` of the address each record was seen from.
        self._per_source: dict[str, int] = {}
        self._max_per_source = max_records_per_source
        self._max_records = max_records
        self._max_per_group = max_records_per_group
        self._max_per_bucket = max_records_per_bucket
        # Batch-randomness buffer for ``_randbelow`` (see sample()).
        self._rand_buf = b""
        self._rand_pos = 0

    # -- mutation ----------------------------------------------------------

    def upsert(self, record: PeerRecord) -> bool:
        """Insert or refresh a peer record; ``False`` when a ceiling is hit.

        An existing key is updated without growing the table, unless it moves to
        a source that already holds ``max_records_per_source``. A new key is
        refused at that ceiling too, once ``max_records`` is reached, once its bucket reaches
        ``max_records_per_bucket``, or once its ``(bucket, group)`` population
        reaches ``max_records_per_group``. The bucket ceiling is the one a
        hostile registrant cannot rotate around: ``group`` is attacker-chosen,
        so the per-group cap alone would let one bucket fill the whole table by
        rotating it. Either refusal lets the caller answer with backpressure
        instead of growing RAM without limit.
        """
        key = (record.cid, record.bucket, record.group)
        previous = self._records.get(key)
        moved = previous is None or previous.ip != record.ip
        source = source_budget_key(record.ip) if moved else ""
        former = source_budget_key(previous.ip) if previous is not None and moved else None
        if (
            moved
            and source != former
            and self._max_per_source is not None
            and self._per_source.get(source, 0) >= self._max_per_source
        ):
            return False
        if previous is None:
            if self._max_records is not None and len(self._records) >= self._max_records:
                return False
            if (
                self._max_per_bucket is not None
                and self._per_bucket.get(record.bucket, 0) >= self._max_per_bucket
            ):
                return False
            group_key = (record.bucket, record.group)
            if (
                self._max_per_group is not None
                and _group_len(self._by_group.get(group_key)) >= self._max_per_group
            ):
                return False
            _group_add(self._by_group, self._pos, group_key, key)
            _cid_add(self._by_cid, key)
            self._per_bucket[record.bucket] = self._per_bucket.get(record.bucket, 0) + 1
        if moved:
            if former is not None:
                self._forget_source(former)
            self._per_source[source] = self._per_source.get(source, 0) + 1
        self._records[key] = record
        return True

    def _forget_source(self, source: str) -> None:
        remaining = self._per_source.get(source, 0) - 1
        if remaining > 0:
            self._per_source[source] = remaining
        else:
            self._per_source.pop(source, None)

    def _drop(self, key: tuple[str, str, str | None]) -> None:
        """Remove ``key`` from ``_records``, every index and both counts."""
        self._forget_source(source_budget_key(self._records.pop(key).ip))
        _group_remove(self._by_group, self._pos, (key[1], key[2]), key)
        _cid_discard(self._by_cid, key)
        remaining = self._per_bucket.get(key[1], 0) - 1
        if remaining > 0:
            self._per_bucket[key[1]] = remaining
        else:
            self._per_bucket.pop(key[1], None)

    def _rebuild_indexes(self) -> None:
        """Rebuild every secondary index from ``_records`` in one linear pass."""
        by_group: _GroupIndex = {}
        by_cid: _CidIndex = {}
        pos: dict[tuple[str, str, str | None], int] = {}
        per_bucket: dict[str, int] = {}
        per_source: dict[str, int] = {}
        for key, record in self._records.items():
            source = source_budget_key(record.ip)
            per_source[source] = per_source.get(source, 0) + 1
            _group_add(by_group, pos, (key[1], key[2]), key)
            _cid_add(by_cid, key)
            per_bucket[key[1]] = per_bucket.get(key[1], 0) + 1
        self._by_group = by_group
        self._by_cid = by_cid
        self._pos = pos
        self._per_bucket = per_bucket
        self._per_source = per_source

    def remove(
        self,
        cid: str,
        bucket: str,
        *,
        source_ip: str | None = None,
    ) -> int:
        """Remove records for ``(cid, bucket)`` regardless of group (leave).

        The ``leave`` frame carries no group field and a CID identifies a peer
        uniquely, so all of the caller's entries in the bucket must go.

        ``source_ip`` narrows the removal to records observed from that source
        IP: the handler's leave policy lets a peer only depart from the network
        it registered from, so a record owned by a *different* source IP must
        survive (it is someone else's registration, not an abuse the caller
        gets to rewrite). ``source_ip=None`` removes everything (token-
        authenticated departures and the token-gated private path).

        Returns the number of records removed.
        """
        entry = self._by_cid.get((cid, bucket))
        if entry is None:
            return 0
        records = self._records
        doomed = [
            key for key in _cid_keys(entry) if source_ip is None or records[key].ip == source_ip
        ]
        for key in doomed:
            self._drop(key)
        return len(doomed)

    def source_ips(self, cid: str, bucket: str) -> list[str]:
        """Observed source IPs of every active record for ``(cid, bucket)``.

        Used by the leave policy to decide whether the sender may be the
        legitimate owner of the registration.
        """
        entry = self._by_cid.get((cid, bucket))
        if entry is None:
            return []
        records = self._records
        return [records[key].ip for key in _cid_keys(entry)]

    def get(
        self,
        cid: str,
        bucket: str,
        group: str | None = None,
        *,
        now: float | None = None,
    ) -> PeerRecord | None:
        """Return the **active** record for the exact key, or ``None``.

        A record past its TTL is absent: it must not block another source from
        claiming the key, and a refresh must not revive it (the peer
        re-registers instead). Ownership decisions (``_may_replace``) and
        ``refresh`` both read through here, so expiry is the single authority.
        """
        record = self._records.get((cid, bucket, group))
        if record is None:
            return None
        now = time.monotonic() if now is None else now
        return record if now < record.expires_at else None

    def prune(self, now: float | None = None, *, max_remove: int | None = None) -> int:
        """Drop expired records; returns the number of removed entries.

        ``max_remove`` caps how many records one sweep drops *individually* (an
        on-request path calls this with a budget so a huge stale backlog cannot
        stall the event loop); a full or mass (>= half) expiry still takes the
        single O(n) clear/rebuild path regardless, which is cheaper than
        re-scanning the table once per removed batch. Left-over expired records
        are picked up by the next sweep.
        """
        now = now if now is not None else time.monotonic()
        # Expiry is the bare ``now >= r.expires_at`` comparison: the sweep is
        # called with a resolved ``now``, so there is no per-record method call
        # to wrap it (one Python call less per record from the TTL sweep).
        expired = [k for k, r in self._records.items() if now >= r.expires_at]
        if not expired:
            return 0
        total = len(self._records)
        # Decide the bulk paths on the UNTRUNCATED count. ``max_remove`` bounds
        # the per-record Python removals of a *small* partial expiry, but must
        # not defeat the O(n) clear/rebuild when a large fraction is stale (a
        # mass expiry after a partition or restart): truncating first would make
        # the background loop rescan the whole table once per removed batch,
        # O((k/budget)*n) instead of a single O(n) pass.
        if len(expired) == total:
            # Full expiry: drop every structure in one C-level pass instead of
            # N dict deletes plus an index rebuild (the DB-equivalent of TRUNCATE).
            self._records.clear()
            self._by_group.clear()
            self._by_cid.clear()
            self._pos.clear()
            self._per_bucket.clear()
            self._per_source.clear()
            return total
        mass_expiry = len(expired) * 2 >= total
        if not mass_expiry and max_remove is not None and len(expired) > max_remove:
            expired = expired[:max_remove]
        if mass_expiry:
            # Mass expiry: one bulk rebuild beats N swap-removes + set discards.
            for key in expired:
                del self._records[key]
            self._rebuild_indexes()
        else:
            for key in expired:
                self._drop(key)
        return len(expired)

    # -- queries -----------------------------------------------------------

    def _randbelow(self, n: int) -> int:
        """Uniform ``int`` in ``[0, n)`` from a batched ``os.urandom`` stream.

        Same rejection technique as CPython's ``_randbelow_with_getrandbits``
        (no modulo bias); indices are read from a refilled batch buffer, so the
        OS randomness syscall happens once per chunk instead of once per draw.
        """
        level = n.bit_length()
        # Draw exactly ``level`` random bits (the same sample space CPython's
        # ``getrandbits`` uses): two bytes would widen the sample space to 2**16
        # and push the acceptance rate of the rejection loop below 2% for n~1000.
        nbytes = (level + 7) // 8
        mask = (1 << level) - 1
        limit = (1 << level) // n * n
        while True:
            if self._rand_pos + nbytes > len(self._rand_buf):
                self._rand_buf = os.urandom(_RANDOM_CHUNK_BYTES)
                self._rand_pos = 0
            value = (
                int.from_bytes(self._rand_buf[self._rand_pos : self._rand_pos + nbytes], "big")
                & mask
            )
            self._rand_pos += nbytes
            if value < limit:
                return value % n

    def _shuffle(self, items: list[_T]) -> None:
        """Fisher–Yates over ``items`` using the batched OS randomness."""
        for i in range(len(items) - 1, 0, -1):
            j = self._randbelow(i + 1)
            items[i], items[j] = items[j], items[i]

    def _active_records(
        self, keys: Sequence[tuple[str, str, str | None]], now: float
    ) -> list[PeerRecord]:
        """Active (unexpired) records for *keys*, one ``records[key]`` lookup per key."""
        records = self._records
        return [record for key in keys if now < (record := records[key]).expires_at]

    def sample(
        self,
        bucket: str,
        group: str | None = None,
        limit: int = DEFAULT_SAMPLE_LIMIT,
        now: float | None = None,
    ) -> list[PeerRecord]:
        """Return a random sample (up to ``limit``) of active peers in the bucket."""
        now = now if now is not None else time.monotonic()
        entry = self._by_group.get((bucket, group))
        if entry is None:
            return []
        keys = _group_keys(entry)
        records = self._records
        n = len(keys)
        k = min(limit, n)
        if k == n:
            # Single ``records[key]`` lookup per key (walrus) instead of a
            # second lookup in the comprehension.
            all_records = self._active_records(keys, now)
            self._shuffle(all_records)
            return all_records
        # n > k: rejection-sample up to a bounded number of distinct draws; if
        # that does not yield k active records (mostly-expired group), fall back
        # to one linear pass. This caps the worst case at O(n) instead of the
        # coupon-collector O(n log n) the unbounded rejection loop would hit.
        result: list[PeerRecord] = []
        chosen: set[int] = set()
        budget = max(4 * k, 64)
        # Bound the *attempts*, never the distinct hits: with ``n < budget``
        # (e.g. 79 keys) collecting ``budget`` distinct indices is impossible, and
        # when fewer than ``k`` sampled records are active the old
        # ``len(chosen) < budget`` guard never became false — one query spun
        # forever at 100% CPU (a partly-expired 21..79-peer group was enough to
        # pin the node). The linear fallback below serves the short case.
        randbelow = self._randbelow
        taken = 0
        attempts = 0
        while taken < k and attempts < budget:
            attempts += 1
            idx = randbelow(n)
            if idx in chosen:
                continue
            chosen.add(idx)
            record = records[keys[idx]]
            if now < record.expires_at:
                result.append(record)
                taken += 1
        if len(result) < k:
            remaining = self._active_records(keys, now)
            self._shuffle(remaining)
            return remaining[:k]
        return result

    def count(self, bucket: str | None = None, group: str | None = None) -> int:
        """Number of active records (optionally filtered)."""
        if bucket is None:
            return len(self._records)
        if group is None:
            # Exact by construction: ``_per_bucket`` is adjusted on every
            # insert/remove and rebuilt on mass expiry, so this is O(1) instead
            # of a full-table scan.
            return self._per_bucket.get(bucket, 0)
        return _group_len(self._by_group.get((bucket, group)))
