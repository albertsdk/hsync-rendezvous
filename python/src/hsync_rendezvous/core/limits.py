"""Transport tuning constants shared by the QUIC and TLS/TCP listeners.

The directional bounds (frame, stream window, per-connection sessions, per-IP
admission) are the node's own anti-amplification and memory policy; keeping them
in one module lets the two transports and the shared session loop agree on the
same numbers without importing each other. ``hsync_common.protocol.rendezvous``
owns the wire contract (frame models, ALPN, idle timeout); this module owns the
node's local bounds.
"""

from __future__ import annotations

# Ingress bound for one rdv/1 frame (a register carries at most 16 endpoints).
# What the node *emits* is bounded separately by MAX_RESPONSE_BYTES.
MAX_FRAME_BYTES = 8192

# Egress bounds of one ``response``: at most MAX_RELAY_ENDPOINTS endpoints per
# relayed peer, and the peer fragments within MAX_RESPONSE_BYTES. They bound what
# an unauthenticated registrant can make the node emit: a 16-endpoint, 50-peer
# maximum would turn an 81-byte query into a ~260 KiB reply, i.e. a
# self-amplifying reflection surface (and a frame far above the ingress bound).
MAX_RELAY_ENDPOINTS = 4
MAX_RESPONSE_BYTES = 32 * 1024

# Per-IP handshake admission and open-connection cap (the CLI also supplies a
# process-wide cap from ResourceLimits); RETRY only stops *amplified* (spoofed)
# handshakes, so the node needs its own budget — full rationale and sizing in
# the ConnectionGuard docstring.
#
# ``HANDSHAKE_RATE_PER_SECOND`` is the per-source CPU ceiling, so it stays the
# anti-flood bound; the burst covers a whole NAT umbrella starting at once,
# because a client opens one connection per exchange and a cold start performs
# a register plus its query burst back to back.
HANDSHAKE_RATE_PER_SECOND = 30
HANDSHAKE_BURST_PER_IP = 400
CONNECTION_ACTIVE_MAX_PER_IP = 256

# One rdv/1 exchange is one bidirectional stream, so a handful of concurrent
# sessions per connection is generous. aioquic hardcodes 128 concurrent bidi
# streams per connection; without this cap a peer could pin 128 session tasks
# (and 128x the per-connection memory budget) with streams it never closes.
# See RendezvousQuicProtocol._spawn_stream.
MAX_SESSIONS_PER_CONNECTION = 4
# Streams one connection may additionally hold for data-relay sessions: the
# listener keeps one control stream plus one stream per relayed peer, so the
# bound has to cover them without letting a connection pin unbounded tasks.
MAX_RELAY_STREAMS_PER_CONNECTION = 32

# QUIC memory bounds. Receive credit follows what the node has read, so these are
# hard limits on the unread bytes it holds (transport/quic_flow.py). A request
# stream carries frames of at most MAX_FRAME_BYTES; a relay stream is a byte
# pipe, whose window over the round trip is its throughput ceiling. The
# connection window covers every relay stream's, so one slow relayed session
# never stalls the others sharing its connection.
MAX_STREAM_DATA_BYTES = 4 * MAX_FRAME_BYTES
MAX_RELAY_STREAM_DATA_BYTES = 128 * 1024
MAX_DATA_BYTES = MAX_RELAY_STREAMS_PER_CONNECTION * MAX_RELAY_STREAM_DATA_BYTES
# Written bytes a stream may hold unacknowledged before its writer is paused.
MAX_SEND_BUFFER_BYTES = 128 * 1024
# How long a closed stream may keep delivering before it is reset.
STREAM_LINGER_TIMEOUT = 10.0

# Default ceilings of one relayed session: reaching either closes it and the
# requester pairs again, so no pairing holds a slot or the uplink indefinitely.
RELAY_SESSION_BYTES_DEFAULT = 4 * 1024**3
RELAY_SESSION_SECONDS_DEFAULT = 3600

# Read deadlines of the rdv/1 request phase (both transports, and the relay
# listener's control line). The idle timer restarts on every received byte, so
# alone it never ends a session that trickles: FRAME_READ_TIMEOUT bounds one
# frame from its first byte to its newline, and SESSION_TIMEOUT bounds the whole
# NDJSON phase of a session (reads and the response writes, which a peer that
# never reads would otherwise stall in drain()). A client exchanges one frame
# per session and a relay session leaves this phase at its hand-off, so neither
# bound is reached by a legitimate peer.
FRAME_READ_TIMEOUT = 10.0
SESSION_TIMEOUT = 60.0

# One TLS/TCP connection = one rdv/1 session. Bounded handshake so a stalled TLS
# handshake (slow-loris, a dead client) cannot pin the guard's active slot
# indefinitely. QUIC bounds the same hazard through aioquic's own handshake
# timeout, so this constant applies to the TLS/TCP accept path only.
TCP_HANDSHAKE_TIMEOUT = 10.0
# Listen backlog of the TLS/TCP listener (the asyncio default, made explicit).
TCP_LISTEN_BACKLOG = 100

# STUN (RFC 5389) shares the QUIC/UDP socket: every direct-data-plane peer sends
# a binding request per punch attempt and per NAT keepalive, and each one is
# answered with a fixed 32-byte (IPv4) / 44-byte (IPv6) reply. The answer is
# unauthenticated (it only reveals the sender's own endpoint), so the node bounds
# the per-source budget — that is the amplification ceiling — and the number of
# tracked sources (the limiter's own memory under source churn).
STUN_RATE_PER_SECOND = 5
STUN_BURST_PER_IP = 20
STUN_MAX_TRACKED_IPS = 16384
# A binding request carries at most a few small attributes (none of which the
# node reads); anything larger is junk, rejected before it costs more than a
# length check.
STUN_MAX_REQUEST_BYTES = 64

__all__ = [
    "CONNECTION_ACTIVE_MAX_PER_IP",
    "FRAME_READ_TIMEOUT",
    "HANDSHAKE_BURST_PER_IP",
    "HANDSHAKE_RATE_PER_SECOND",
    "MAX_DATA_BYTES",
    "MAX_FRAME_BYTES",
    "MAX_RELAY_STREAMS_PER_CONNECTION",
    "MAX_RELAY_STREAM_DATA_BYTES",
    "MAX_SEND_BUFFER_BYTES",
    "MAX_SESSIONS_PER_CONNECTION",
    "MAX_STREAM_DATA_BYTES",
    "RELAY_SESSION_BYTES_DEFAULT",
    "RELAY_SESSION_SECONDS_DEFAULT",
    "SESSION_TIMEOUT",
    "STREAM_LINGER_TIMEOUT",
    "STUN_BURST_PER_IP",
    "STUN_MAX_REQUEST_BYTES",
    "STUN_MAX_TRACKED_IPS",
    "STUN_RATE_PER_SECOND",
    "TCP_HANDSHAKE_TIMEOUT",
    "TCP_LISTEN_BACKLOG",
]
