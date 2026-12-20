"""``rdv/1`` request handling — pure logic, no network transport.

``RendezvousHandler`` is the transport-agnostic request state machine: it owns
the in-memory routing table, the register/refresh/query/leave/relay pipeline and
the STUN-echo reply builder. The token policy and every per-IP/per-bucket budget
live in :mod:`hsync_rendezvous.core.handler_policy`; the handler only composes them
and serializes the outcome. It receives raw frame bytes, validates them in a
single pass and returns the serialized JSON reply (or ``None`` to drop); the
QUIC/TCP layers only do framing and write the reply back.

No-log invariant: nothing in this module ever opens a file for writing.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable, Mapping
from typing import Literal

from hsync_common.protocol.rendezvous import (
    RDV_FRAME_ADAPTER,
    BucketProto,
    RdvError,
    RdvFrame,
    RdvLeave,
    RdvQuery,
    RdvQueryError,
    RdvRefresh,
    RdvRegister,
    RdvRelayAttach,
    RdvRelayConnect,
    RdvRelayListen,
    RdvRelayPing,
)
from hsync_common.ratelimit import TokenBucketLimiter
from hsync_common.time_utils import to_iso_seconds
from pydantic import SecretStr, ValidationError

from hsync_rendezvous.core.diagnostics import debug_enabled, debug_event, debug_log
from hsync_rendezvous.core.handler_policy import (
    BAD_TOKEN_IP_LIMIT,
    OP_IP_BURST,
    OP_IP_RATE_PER_SECOND,
    PARSE_IP_BURST,
    PARSE_IP_LIMIT,
    QUERY_IP_BURST,
    QUERY_IP_LIMIT,
    QUERY_PAIR_BURST,
    QUERY_PAIR_LIMIT,
    REGISTER_PAIR_BURST,
    REGISTER_PAIR_LIMIT,
    RELAY_CONNECT_BURST,
    RELAY_CONNECT_LIMIT,
    RELAY_LISTEN_BURST,
    RELAY_LISTEN_LIMIT,
    WINDOW_SECONDS,
    AuthorizationPolicy,
    RequestRateLimits,
)
from hsync_rendezvous.core.limits import MAX_RESPONSE_BYTES
from hsync_rendezvous.core.relay import RelayHandoff, RelayQuotas, RelayRegistry
from hsync_rendezvous.core.resources import ResourceLimits
from hsync_rendezvous.core.routing import DEFAULT_TTL, PeerRecord, RoutingTable
from hsync_rendezvous.core.stats import DropReason, LimitName, NodeStats
from hsync_rendezvous.core.wire import ack_bytes, peer_fragment, response_bytes
from hsync_rendezvous.protocol.relay_wire import error_frame

__all__ = [
    "BAD_TOKEN_IP_LIMIT",
    "OP_IP_BURST",
    "OP_IP_RATE_PER_SECOND",
    "PARSE_IP_BURST",
    "PARSE_IP_LIMIT",
    "QUERY_IP_BURST",
    "QUERY_IP_LIMIT",
    "QUERY_PAIR_BURST",
    "QUERY_PAIR_LIMIT",
    "REGISTER_PAIR_BURST",
    "REGISTER_PAIR_LIMIT",
    "RELAY_CONNECT_BURST",
    "RELAY_CONNECT_LIMIT",
    "RELAY_LISTEN_BURST",
    "RELAY_LISTEN_LIMIT",
    "WINDOW_SECONDS",
    "RendezvousConfigError",
    "RendezvousHandler",
]

# Internal authorization outcome used by register/refresh/query.
_AuthResult = Literal["ok", "token_required", "rate_limited"]

# TTL sweep cadence (spec: prune every 15 s).
_PRUNE_INTERVAL_SECONDS = 15.0

# Max expired records one request-path sweep may remove (see _maybe_prune).
REQUEST_PATH_PRUNE_BUDGET = 2048

# Bytes of a ``response`` reserved for the envelope around the peer fragments
# (protocol_version/type/count/ttl/error/retry_after), so the relayed fragments
# can fill the rest of MAX_RESPONSE_BYTES without the frame exceeding it.
_ENVELOPE_RESERVE_BYTES = 256


class RendezvousConfigError(RuntimeError):
    """Invalid operator configuration (fail fast at startup, never silently)."""


_LAST_UTC_SECOND = -1
_LAST_UTC_Z = ""


def _utc_now_z() -> str:
    """UTC timestamp in the fixture format ``2026-10-09T10:00:00Z``.

    Cached per wall-clock second: the format has one-second resolution, so every
    ACK inside the same second carries the identical string, and a registration
    burst skips one formatting call per frame (the cache key is the epoch second;
    a clock step still forces a reformat).
    """
    global _LAST_UTC_SECOND, _LAST_UTC_Z
    now = time.time()
    second = int(now)
    if second != _LAST_UTC_SECOND:
        _LAST_UTC_Z = to_iso_seconds(second)
        _LAST_UTC_SECOND = second
    return _LAST_UTC_Z


class RendezvousHandler:
    """Matchmaker core: routing + authorization (token policy / private) + anti-abuse limits."""

    def __init__(
        self,
        *,
        ttl: float = DEFAULT_TTL,
        protected_buckets: Iterable[str] = (),
        private: bool = False,
        group_keys: Mapping[str, SecretStr] | None = None,
        routing: RoutingTable | None = None,
        enforce_rate_limits: bool = True,
        limits: ResourceLimits | None = None,
        stats: NodeStats | None = None,
        relay_enabled: bool = True,
        relay_idle_timeout: float = 120.0,
        relay_session_bytes: int = 0,
        relay_bytes_per_second: int = 0,
        node_fingerprint: str | None = None,
    ) -> None:
        self.ttl = ttl
        # Peer-free operational counters (RAM only). The level is updated where a
        # record changes, so the peak is event-exact instead of sampled.
        self.stats = stats if stats is not None else NodeStats()
        # Memory ceilings are host-derived unless a caller (tests, embedding)
        # supplies them explicitly; they bound the routing table and the
        # rate-limiter key population.
        self.limits = limits if limits is not None else ResourceLimits.detect()
        self.routing = (
            routing
            if routing is not None
            else RoutingTable(
                max_records=self.limits.max_peer_records,
                max_records_per_group=self.limits.max_records_per_group,
                max_records_per_bucket=self.limits.max_records_per_bucket,
            )
        )
        # ``None`` sentinel forces the first handle() to sweep; a 0.0 seed would
        # skip the first sweep when monotonic() < prune_interval (recent boot).
        self._last_prune: float | None = None
        protected = set(protected_buckets)
        # The expected tokens are derived per TLS identity (bind_identity); the
        # key itself never enters any record.
        keys: dict[str, bytes] = {
            bucket: key.get_secret_value().encode("utf-8")
            for bucket, key in (group_keys or {}).items()
        }
        missing = protected - keys.keys()
        if missing:
            names = ", ".join(sorted(missing))
            raise RendezvousConfigError(
                f"protected bucket(s) without a group key: {names} "
                "(provide the key via HSYNC_RENDEZVOUS_KEYS_FD / --keys-fd)"
            )
        if private and not keys:
            # Fail fast instead of serving a node that refuses every frame:
            # private mode is only meaningful with at least one group key.
            raise RendezvousConfigError(
                "private node without any group key: every bucket would be "
                "refused (provide at least one 'bucket=<hex-key>' line via "
                "HSYNC_RENDEZVOUS_KEYS_FD / --keys-fd)"
            )

        # The two pre-mutation policies are independent of the routing table:
        # one owns the token decision, the other every per-IP/permutation budget.
        self.auth = AuthorizationPolicy(
            private=private,
            protected_buckets=protected,
            keys=keys,
        )
        if node_fingerprint is not None:
            self.bind_identity(node_fingerprint)
        self.rate_limits = RequestRateLimits(
            max_keys=self.limits.max_limiter_keys,
            enforce=enforce_rate_limits,
        )
        # The relay is on by default: only a node started with ``--no-relay``
        # answers every relay frame with ``relay_unavailable`` and creates no
        # relay state.
        self.relay = RelayRegistry(
            enabled=relay_enabled,
            quotas=RelayQuotas(
                max_sessions=self.limits.max_relay_sessions,
                max_sessions_per_ip=self.limits.max_relay_sessions_per_ip,
                max_sessions_per_bucket=self.limits.max_relay_sessions_per_bucket,
                session_bytes=relay_session_bytes,
                bytes_per_second=relay_bytes_per_second,
            ),
            stats=self.stats,
            idle_timeout=relay_idle_timeout,
            ttl=int(self.ttl),
        )
        debug_event(
            "handler ready",
            ttl=int(self.ttl),
            private=self.auth.private,
            protected_buckets=len(self.auth.protected),
            group_keys=len(keys),
            rate_limits=self.rate_limits.enforce,
            max_peer_records=self.limits.max_peer_records,
            max_limiter_keys=self.limits.max_limiter_keys,
            relay=relay_enabled,
            max_relay_sessions=self.limits.max_relay_sessions,
        )

    # ------------------------------------------------------------------ API

    def _maybe_prune(self) -> None:
        """Run a TTL sweep at most once per prune_interval.

        The request-path sweep carries a removal budget: pruning runs
        synchronously inside the frame handler, so a node that fell far behind
        (huge stale backlog, e.g. after a vanished upstream or under a burst)
        must not do the whole sweep on the event loop in one go — the
        background sweep (with no budget) converges within one interval
        anyway.
        """
        now = time.monotonic()
        last = self._last_prune
        if last is None or now - last >= _PRUNE_INTERVAL_SECONDS:
            self.prune(now, max_remove=REQUEST_PATH_PRUNE_BUDGET)
            self._last_prune = now

    def bind_identity(self, fingerprint: str) -> None:
        """Accept bucket tokens bound to the TLS identity with ``fingerprint``.

        Called by every listener start for the identity it serves: a token is
        derived from the node's certificate, so a gated bucket is refused until
        its listener's identity is bound.
        """
        self.auth.bind_identity(fingerprint)

    def note_drop(self, reason: DropReason) -> None:
        """Count one frame dropped without a reply.

        Public because the transport owns some of those drops (an oversized frame
        in ``session.py``); routing every drop through one method keeps the
        ``hsync_rendezvous_drops_total`` reason set closed.
        """
        self.stats.drop(reason)

    def handle(
        self,
        raw: bytes | str,
        *,
        peer_ip: str,
        peer_port: int,
        proto: BucketProto = "udp",
    ) -> bytes | RelayHandoff | None:
        """Process one raw NDJSON frame; return the reply, a relay handoff or ``None``.

        Malformed / unknown frames are silently dropped (no-log, no oracle). A
        relay frame returns a :class:`RelayHandoff` instead of bytes: its work
        needs the connection's streams, which this transport-agnostic core does
        not own. ``proto`` is the transport the frame arrived on (``udp`` for
        QUIC, ``tcp`` for TLS/TCP); it tags the STUN-echo ``ack``.
        """
        frame = self._parse_frame(raw, peer_ip=peer_ip, peer_port=peer_port)
        if frame is None:
            return None
        # Admission is charged only for VALID frames (malformed/unknown frames
        # stay silently dropped and are bounded by their own budget).
        refused = self._charge_or_refuse(
            self.rate_limits.ops_ip,
            self.rate_limits.ip_key(peer_ip),
            name="ops_ip",
            peer=f"{peer_ip}:{peer_port}",
        )
        if refused is not None:
            return refused

        # Prune expired records periodically (spec: every 15 s) so memory does
        # not grow unbounded under sustained load. Runs on the first handle()
        # (self._last_prune is None) and then once per prune_interval.
        self._maybe_prune()

        if debug_enabled():
            debug_event(
                f"frame {frame.type}",
                peer=f"{peer_ip}:{peer_port}",
                cid=getattr(frame, "cid", None),
                bucket=getattr(frame, "bucket", None),
                group=getattr(frame, "group", None),
            )
        return self._dispatch(frame, peer_ip, peer_port, proto)

    def _parse_frame(
        self,
        raw: bytes | str,
        *,
        peer_ip: str,
        peer_port: int,
    ) -> RdvFrame | None:
        """Validate one raw frame, charging the malformed-frame budget on failure.

        Pre-parse gate: once an IP has exhausted its malformed-frame budget every
        further frame from it is dropped BEFORE the parser runs, so a parse storm
        costs no CPU beyond the line read. A well-behaved IP never drains that
        budget (only invalid frames charge it), so its valid traffic is
        unaffected; only an IP that actually flooded invalid frames is gated
        wholesale (the documented anti-abuse trade-off).
        """
        if not self.rate_limits.parse_allowed(peer_ip):
            self.stats.limit_hit("parse_ip")
            self.note_drop("pre_parse_gate")
            if debug_enabled():
                debug_event(
                    "drop pre-parse over-budget", peer=f"{peer_ip}:{peer_port}", bytes=len(raw)
                )
            return None
        try:
            return RDV_FRAME_ADAPTER.validate_json(raw)
        except ValidationError:
            # Charge the budget that gates the check above; the drop stays a
            # silent no-op (no oracle) and invalid frames never drain the
            # VALID-frame per-IP admission.
            self.note_drop("invalid_frame")
            self.rate_limits.charge_parse(peer_ip)
            if debug_enabled():
                debug_event("drop invalid-frame", peer=f"{peer_ip}:{peer_port}", bytes=len(raw))
            return None

    def _dispatch(
        self, frame: RdvFrame, peer_ip: str, peer_port: int, proto: BucketProto = "udp"
    ) -> bytes | RelayHandoff | None:
        """Route a validated frame to its handler (``leave``/``ping`` produce no reply)."""
        match frame:
            case RdvRegister():
                return self._register(frame, peer_ip, peer_port, proto)
            case RdvRefresh():
                return self._refresh(frame, peer_ip, peer_port, proto)
            case RdvLeave():
                self._leave(frame, peer_ip)
                return None
            case RdvQuery():
                return self._query(frame, peer_ip)
            case RdvRelayPing():
                # Keepalive on a listener's control stream: the stream is already
                # held open by the relay coroutine, so there is nothing to answer.
                return None
            case _:
                return self._relay(frame, peer_ip, peer_port)

    def _relay(
        self,
        model: RdvRelayListen | RdvRelayConnect | RdvRelayAttach,
        peer_ip: str,
        peer_port: int,
    ) -> bytes | RelayHandoff | None:
        """Authorize one relay frame and hand its stream to the registry.

        ``relay_listen``/``relay_connect`` keep a framed stream, so a refusal is a
        ``relay_error`` line. ``relay_attach`` arrives on a stream that becomes
        opaque immediately, so a refusal is expressed as an unauthorized handoff
        (the registry closes the stream).
        """
        if not self.relay.enabled:
            if isinstance(model, RdvRelayAttach):
                self.note_drop("relay_attach_refused")
                return RelayHandoff(model, authorized=False)
            return self._relay_refusal("relay_unavailable", None)
        if isinstance(model, RdvRelayAttach):
            authorized = self._authorize(model.bucket, model.bucket_token, peer_ip) == "ok"
            if not authorized:
                self.note_drop("relay_attach_refused")
            return RelayHandoff(model, authorized=authorized)
        # relay_listen / relay_connect pass through one charge->authorize->handoff
        # flow on their own per-(IP, bucket) budget; relay_listen additionally
        # requires ownership of the rendezvous record it opens a relay in (a
        # third party cannot make the node accept a session the record owner
        # never offered).
        if self.rate_limits.enforce:
            listen = isinstance(model, RdvRelayListen)
            limiter = (
                self.rate_limits.relay_listen_pair
                if listen
                else self.rate_limits.relay_connect_pair
            )
            refused = self._charge_or_refuse(
                limiter,
                self.rate_limits.pair_key(peer_ip, model.bucket),
                name="relay_listen_pair" if listen else "relay_connect_pair",
                cid=model.cid,
                bucket=model.bucket,
                peer=f"{peer_ip}:{peer_port}",
                refusal=lambda limiter, key: self._relay_refusal(
                    "rate_limited", limiter.retry_after(key)
                ),
            )
            if refused is not None:
                return refused
        if self._authorize(model.bucket, model.bucket_token, peer_ip) != "ok":
            return self._relay_refusal("token_required", None)
        if isinstance(model, RdvRelayListen) and not self._may_listen(
            model.cid, model.bucket, model.group, peer_ip
        ):
            self._drop_foreign_source(
                "relay_listen dropped foreign-source",
                cid=model.cid,
                bucket=model.bucket,
                peer=f"{peer_ip}:{peer_port}",
            )
            return None
        return RelayHandoff(model)

    def _relay_refusal(self, error: RdvError, retry_after: int | None) -> bytes:
        """Serialize one uniform ``relay_error`` refusal (no bucket oracle)."""
        self.stats.refusal(error)
        return error_frame(error, retry_after=retry_after)

    def prune(self, now: float | None = None, *, max_remove: int | None = None) -> int:
        """Drop expired records (TTL sweep); returns number removed."""
        removed = self.routing.prune(now, max_remove=max_remove)
        if now is None:
            # Background sweep only: also bound the rate-limiter state. Evicting
            # fully-refilled buckets is behaviour-identical to keeping them, and
            # keeping this off the request path avoids adding latency to a frame.
            self.rate_limits.evict_stale()
            # Keep the request-side gating in sync so handle() does not
            # redundantly re-sweep right after this one.
            self._last_prune = time.monotonic()
        if removed:
            self.stats.peers_changed(self.routing.count(), expired=removed)
            debug_log(f"prune removed {removed} expired record(s)")
        return removed

    @property
    def prune_interval(self) -> float:
        return _PRUNE_INTERVAL_SECONDS

    # ------------------------------------------------------------- register

    def _register(
        self, model: RdvRegister, peer_ip: str, peer_port: int, proto: BucketProto = "udp"
    ) -> bytes | None:
        refused = self._admit(
            "register",
            self.rate_limits.register_pair,
            model.bucket,
            model.bucket_token,
            peer_ip,
            peer_port,
            cid=model.cid,
        )
        if refused is not None:
            return refused
        if not self._may_replace(model.cid, model.bucket, model.group, peer_ip):
            # A foreign source must not overwrite a live registration it does
            # not own (the source-IP ownership rule, like leave): the frame is
            # dropped silently and the existing record survives.
            self._drop_foreign_source(
                "register dropped foreign-source",
                cid=model.cid,
                bucket=model.bucket,
                peer=f"{peer_ip}:{peer_port}",
            )
            return None

        record = PeerRecord.from_register(model, peer_ip=peer_ip)
        record.touch(self.ttl)
        if not self.routing.upsert(record):
            # Bounded table: reclaim expired entries once, then signal
            # backpressure with ``overloaded`` (the node is at its host-derived
            # ceiling — not a client abuse signal) instead of growing RAM without
            # limit. Pass ``now`` so this request-path sweep stays record-only
            # (limiter eviction is the background sweep's job).
            self.prune(time.monotonic(), max_remove=REQUEST_PATH_PRUNE_BUDGET)
            if not self.routing.upsert(record):
                if debug_enabled():
                    debug_event(
                        "register refused table-full",
                        cid=model.cid,
                        bucket=model.bucket,
                        peer=f"{peer_ip}:{peer_port}",
                        error="overloaded",
                    )
                return self._response(
                    peers=[], error="overloaded", retry_after=max(1, int(self.ttl))
                )
        # Materialize the wire projection now: the record depends only on its own
        # fields, so paying it once at register (~6 µs) keeps every later query
        # flat instead of paying it on the first sample of each peer.
        peer_fragment(record)
        self.stats.peers_changed(self.routing.count(), written=True)
        if debug_enabled():
            debug_event(
                "register ack",
                cid=model.cid,
                bucket=model.bucket,
                peer=f"{peer_ip}:{peer_port}",
                endpoints=len(model.endpoints),
                reachable=record.reachable,
                capacity=model.capacity,
                connected=record.connected,
                ttl=int(self.ttl),
            )
        return self._ack(peer_ip, peer_port, proto=proto)

    def _refresh(
        self, model: RdvRefresh, peer_ip: str, peer_port: int, proto: BucketProto = "udp"
    ) -> bytes | None:
        refused = self._admit(
            "refresh",
            self.rate_limits.register_pair,
            model.bucket,
            model.bucket_token,
            peer_ip,
            peer_port,
            cid=model.cid,
        )
        if refused is not None:
            return refused

        record = self.routing.get(model.cid, model.bucket, model.group)
        if record is None:
            # refresh must not create: an unknown CID is silently dropped so the
            # client falls back to a full register. Clean, anti-abuse.
            if debug_enabled():
                debug_event(
                    "refresh dropped unknown-record",
                    cid=model.cid,
                    bucket=model.bucket,
                    peer=f"{peer_ip}:{peer_port}",
                )
            return None
        if not self._may_replace(model.cid, model.bucket, model.group, peer_ip):
            # A foreign source must not renew someone else's record either;
            # otherwise an attacker's overwrite (or a stale entry) would be kept
            # alive by the victim's own refresh loop.
            self._drop_foreign_source(
                "refresh dropped foreign-source",
                cid=model.cid,
                bucket=model.bucket,
                peer=f"{peer_ip}:{peer_port}",
            )
            return None
        record.touch(self.ttl)
        if model.connected is not None and model.connected != record.connected:
            record.connected = model.connected
            # ``connected`` is part of the wire projection: drop the cached
            # fragment, then rebuild it so the next query reflects the refreshed
            # count without paying the pydantic rebuild on the query path.
            record.wire = None
            peer_fragment(record)
        if debug_enabled():
            debug_event(
                "refresh ack",
                cid=model.cid,
                bucket=model.bucket,
                peer=f"{peer_ip}:{peer_port}",
                connected=record.connected,
            )
        return self._ack(peer_ip, peer_port, proto=proto)

    def _drop_foreign_source(self, event: str, *, cid: str, bucket: str, peer: str) -> None:
        """Count a foreign-source drop and emit the opt-in debug event."""
        self.note_drop("foreign_source")
        if debug_enabled():
            debug_event(event, cid=cid, bucket=bucket, peer=peer)

    def _may_replace(self, cid: str, bucket: str, group: str | None, peer_ip: str) -> bool:
        """Whether ``peer_ip`` may create/replace the ``(cid, bucket, group)`` record.

        An absent **or expired** record is always claimable: ``RoutingTable.get``
        only returns live records, so a TTL lapse never leaves a stale claim
        blocking the rightful owner. A live record is owned by the source network
        it registered from: only the same source IP may replace or renew it,
        unless the frame was already token-authorized (a protected or private
        bucket), which authenticates bucket membership from any source — the
        same model ``leave`` uses.
        """
        record = self.routing.get(cid, bucket, group)
        if record is None or record.ip == peer_ip:
            return True
        return self.auth.gates(bucket)

    def _may_listen(self, cid: str, bucket: str, group: str | None, peer_ip: str) -> bool:
        """Whether ``peer_ip`` may open the relay listener of ``(cid, bucket, group)``.

        A listener exists only for a **live** record its sender owns (same
        source IP, or a token-authorized frame on a gated bucket): without the
        record requirement anyone could claim the listener of a CID that is not
        registered under that exact key and receive the sessions addressed to it.
        """
        if self.routing.get(cid, bucket, group) is None:
            return False
        return self._may_replace(cid, bucket, group, peer_ip)

    def _leave(self, model: RdvLeave, peer_ip: str) -> None:
        """Remove the record; unauthorized departures are silently ignored.

        Three authorization paths, in order:
            1. private node: the protected-bucket token check applies exactly
               as for register/refresh/query;
            2. protected bucket on an open node: a valid token authenticates
               the departure from any source IP;
            3. open bucket (the default): a departure is honoured only from
               the source network the peer registered from (same observed IP).
               A ``leave`` from any other IP is ignored, so an attacker who
               knows a ``(cid, bucket)`` pair can no longer evict someone else.
               A peer behind a NAT rebound keeps its TTL (60 s) as before: it
               re-registers with the next cycle.

        The failed-token budget is charged exactly as for register/refresh/
        query when a token was checked. The spec has no response frame for
        ``leave``, so every refusal stays a silent drop.
        """
        source_ip: str | None
        if self.auth.private:
            if self._authorize(model.bucket, model.bucket_token, peer_ip) != "ok":
                if debug_enabled():
                    debug_event("leave refused", cid=model.cid, bucket=model.bucket, peer=peer_ip)
                return
            source_ip = None
        elif peer_ip in self.routing.source_ips(model.cid, model.bucket):
            # Open bucket: honour the departure only from the source network the
            # peer registered from, so a foreign (cid, bucket) cannot evict it.
            source_ip = peer_ip
        elif (
            model.bucket in self.auth.protected
            and self._authorize(model.bucket, model.bucket_token, peer_ip) == "ok"
        ):
            source_ip = None
        else:
            self._drop_foreign_source(
                "leave ignored foreign-source",
                cid=model.cid,
                bucket=model.bucket,
                peer=peer_ip,
            )
            return
        self.routing.remove(model.cid, model.bucket, source_ip=source_ip)
        self.stats.peers_changed(self.routing.count())
        if debug_enabled():
            debug_event("leave removed", cid=model.cid, bucket=model.bucket, peer=peer_ip)

    def _query(self, model: RdvQuery, peer_ip: str) -> bytes:
        # With limits disabled both charges are no-ops (and the pair key is
        # never needed), so the whole block is skipped on that seam.
        if self.rate_limits.enforce:
            pair_key = self.rate_limits.pair_key(peer_ip, model.bucket)
            refused = self._charge_or_refuse(
                self.rate_limits.query_pair,
                pair_key,
                name="query_pair",
                bucket=model.bucket,
                peer=peer_ip,
            )
            if refused is not None:
                return refused
            # Aggregate per-IP cap across every bucket: one source cannot sweep
            # the bucket namespace to enumerate the peer population.
            refused = self._charge_or_refuse(
                self.rate_limits.query_ip,
                self.rate_limits.ip_key(peer_ip),
                name="query_ip",
                bucket=model.bucket,
                peer=peer_ip,
            )
            if refused is not None:
                return refused
        refused = self._authorize_or_refuse(
            "query", model.bucket, model.bucket_token, peer_ip, peer_display=peer_ip
        )
        if refused is not None:
            return refused

        records = self.routing.sample(model.bucket, model.group, model.limit)
        # The fragment is already materialized by register/refresh, so the query
        # path reuses each record's cached bytes instead of rebuilding the model.
        # The debug-only cid list is derived from the first ``len(peers)`` records
        # instead of a parallel list the hot path never reads.
        budget = MAX_RESPONSE_BYTES - _ENVELOPE_RESERVE_BYTES
        peers: list[bytes] = []
        for record in records:
            fragment = peer_fragment(record)
            size = len(fragment)
            if size > budget:
                break
            peers.append(fragment)
            budget -= size
        if debug_enabled():
            debug_event(
                "query response",
                bucket=model.bucket,
                group=model.group,
                peer=peer_ip,
                peers=len(peers),
                cids=[record.cid for record in records[: len(peers)]],
            )
        return self._response(peers=peers, error=None, retry_after=None)

    # -------------------------------------------------------------- helpers

    def _authorize(self, bucket: str, token: str | None, peer_ip: str) -> _AuthResult:
        """Token-gated buckets are verified in constant time.

        Policy: an **open** node gates only the buckets the operator declared
        ``--protected-bucket``; a **private** node (``--private``) gates every
        bucket. The refusal is uniform (`token_required`) either way, so neither
        a wrong/missing token nor an unprovisioned bucket reveals that some
        other bucket exists or is provisioned. The comparison runs in constant
        time on the same 64-byte shapes whether or not the bucket has a key, so
        timing does not reveal the provisioned set either.
        """
        if self.auth.authorize(bucket, token):
            return "ok"
        # Failed authorization: same uniform answer, same per-IP budget. On a
        # private node a bucket with no key loaded lands here as well.
        if self.rate_limits.allow_bad_token(peer_ip):
            return "token_required"
        self.stats.limit_hit("bad_token_ip")
        return "rate_limited"

    def _authorize_or_refuse(
        self,
        event: str,
        bucket: str,
        token: str | None,
        peer_ip: str,
        *,
        peer_display: str,
        cid: str | None = None,
    ) -> bytes | None:
        """Authorize a bucket; return the refusal bytes, or ``None`` when admitted.

        One place owns the token policy's refusal shape (debug line + response), so
        register/refresh/query cannot drift.
        """
        result = self._authorize(bucket, token, peer_ip)
        if result == "ok":
            return None
        if debug_enabled():
            debug_event(
                f"{event} refused",
                cid=cid,
                bucket=bucket,
                peer=peer_display,
                reason=result,
            )
        return self._refusal(result, peer_ip)

    def _admit(
        self,
        event: str,
        limiter: TokenBucketLimiter,
        bucket: str,
        token: str | None,
        peer_ip: str,
        peer_port: int,
        *,
        cid: str | None = None,
    ) -> bytes | None:
        """Charge the per-(IP, bucket) limiter, then authorize; ``None`` = admitted.

        Shared by register and refresh. The limiter is keyed by (source IP,
        bucket) so a single abusive source cannot exhaust a budget shared with
        every other peer of the bucket.
        """
        # When rate limits are disabled every ``_charge_or_refuse`` is a no-op,
        # so the (IP, bucket) key string is not built either.
        if self.rate_limits.enforce:
            pair_key = self.rate_limits.pair_key(peer_ip, bucket)
            refused = self._charge_or_refuse(
                limiter,
                pair_key,
                name="register_pair",
                cid=cid,
                bucket=bucket,
                peer=f"{peer_ip}:{peer_port}",
            )
            if refused is not None:
                return refused
        return self._authorize_or_refuse(
            event, bucket, token, peer_ip, peer_display=f"{peer_ip}:{peer_port}", cid=cid
        )

    def _charge_or_refuse(
        self,
        limiter: TokenBucketLimiter,
        key: str,
        *,
        name: LimitName,
        peer: str,
        cid: str | None = None,
        bucket: str | None = None,
        refusal: Callable[[TokenBucketLimiter, str], bytes] | None = None,
    ) -> bytes | None:
        """Consume one token from ``limiter``; return the refusal bytes, or ``None``.

        One place owns the shared "charge -> count -> debug -> refuse" shape of the
        per-IP and per-(IP, bucket) limits, so register, refresh, query, the relay
        budgets and the admission gate cannot drift, and the ``limiter`` label of
        ``hsync_rendezvous_limit_hits_total`` cannot either. ``refusal`` overrides
        the uniform ``response`` refusal with the relay's ``relay_error`` line.
        """
        if self.rate_limits.limit_ok(limiter, key):
            return None
        self.stats.limit_hit(name)
        if debug_enabled():
            debug_event(f"{name} rate_limited", cid=cid, bucket=bucket, peer=peer)
        if refusal is not None:
            return refusal(limiter, key)
        return self._rate_limited(limiter, key)

    def _refusal(self, error: Literal["token_required", "rate_limited"], peer_ip: str) -> bytes:
        if error == "rate_limited":
            return self._rate_limited_peer(peer_ip)
        return self._response(peers=[], error=error, retry_after=None)

    def _rate_limited(self, limiter: TokenBucketLimiter, key: str) -> bytes:
        return self._response(
            peers=[],
            error="rate_limited",
            retry_after=limiter.retry_after(key),
        )

    def _rate_limited_peer(self, peer_ip: str) -> bytes:
        return self._response(
            peers=[],
            error="rate_limited",
            retry_after=self.rate_limits.bad_token_retry_after(peer_ip),
        )

    def _response(
        self,
        *,
        peers: list[bytes],
        error: RdvQueryError | None,
        retry_after: int | None,
    ) -> bytes:
        """Assemble the response envelope (byte layout lives in ``wire.py``).

        The one place every ``response`` refusal passes through, so
        ``hsync_rendezvous_refusals_total`` counts each one exactly once.
        """
        if error is not None:
            self.stats.refusal(error)
        return response_bytes(ttl=self.ttl, peers=peers, error=error, retry_after=retry_after)

    def _ack(self, peer_ip: str, peer_port: int, *, proto: BucketProto = "udp") -> bytes:
        # STUN-echo: reply with the source endpoint the datagrams actually
        # arrived from (observed port = the NAT-mapped public port, if any).
        # ``proto`` is the transport the frame arrived on: the client uses the
        # observed host (with its own p2p listen port) as a fallback candidate.
        return ack_bytes(
            ttl=self.ttl,
            peer_ip=peer_ip,
            peer_port=peer_port,
            proto=proto,
            server_time=_utc_now_z(),
        )
