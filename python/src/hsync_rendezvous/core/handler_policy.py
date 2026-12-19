"""Authorization and rate-limit policy for the ``rdv/1`` request handler.

``RendezvousHandler`` owns routing and the request pipeline; this module owns the
two orthogonal policies it applies before a record mutation:

* :class:`AuthorizationPolicy` — which buckets are token-gated, the constant-time
  token comparison for the buckets the operator declared protected (or every
  bucket in private mode), and the uniform ``token_required`` outcome.
* :class:`RequestRateLimits` — every per-IP/per-(IP, bucket) token bucket, the
  malformed-frame pre-parse gate, and the failed-token budget.

Keeping them separate makes the policy testable without a routing table and keeps
the handler focused on the state machine; the budgets stay in one place so the
metric label set and the sizing rules cannot drift.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from hsync_rendezvous.core.ratelimit import TokenBucketLimiter
from hsync_rendezvous.core.source import source_key
from hsync_rendezvous.core.tokens import (
    constant_time_equals,
    derive_bucket_token,
    is_valid_bucket_token,
)
from hsync_rendezvous.protocol.frames import BUCKET_TOKEN_LEN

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
    "AuthorizationPolicy",
    "RequestRateLimits",
]

# Token authorization / spec rate limits (in-memory token buckets). Budgets are
# per minute over ``WINDOW_SECONDS`` unless stated otherwise. Sizing rules (§Auth
# of the spec):
#   * a client opens one connection per exchange, so the per-IP admission never
#     exceeds the transport guard (``limits.HANDSHAKE_*``);
#   * a source's query budget stays inside the egress it may pin — 5 query/s is
#     ~160 KiB/s at the ``MAX_RESPONSE_BYTES`` worst case;
#   * a bucket may spend at most half of its source's aggregate budget, so one
#     group cannot starve the other groups behind the same NAT;
#   * a burst covers a simultaneous start of a whole NAT umbrella, while the
#     sustained rate stays the per-source anti-abuse ceiling;
#   * a per-(IP, bucket) budget always serves the fastest cadence a client may
#     configure, so a correctly configured client is never refused.
OP_IP_RATE_PER_SECOND = 20.0  # per-IP admission over every valid frame
OP_IP_BURST = 400
QUERY_PAIR_LIMIT = 150  # query per (IP, bucket)
QUERY_PAIR_BURST = 160
QUERY_IP_LIMIT = 300  # query per IP across every bucket (anti-enumeration)
QUERY_IP_BURST = 320
REGISTER_PAIR_LIMIT = 120  # register/refresh per (IP, bucket)
REGISTER_PAIR_BURST = 80
RELAY_CONNECT_LIMIT = 60  # relay_connect per (IP, bucket)
RELAY_CONNECT_BURST = 40
RELAY_LISTEN_LIMIT = 20  # relay_listen per (IP, bucket): reconnect churn only
RELAY_LISTEN_BURST = 10
BAD_TOKEN_IP_LIMIT = 60  # failed-token attempts per IP
# Malformed/unknown frames: own budget per IP; it also gates the parser, so an IP
# that exhausts it is dropped before parsing.
PARSE_IP_LIMIT = 240  # invalid frames per IP per minute
PARSE_IP_BURST = 240
WINDOW_SECONDS = 60.0

# Compared when a bucket has no provisioned key, so the authorization path costs
# the same whether or not the bucket is provisioned.
_DUMMY_TOKEN = "0" * BUCKET_TOKEN_LEN


class AuthorizationPolicy:
    """The node's bucket-token policy, independent of routing and transport.

    An **open** node gates only the buckets the operator declared protected; a
    **private** node gates every bucket. The comparison always runs on the same
    64-byte shapes, even for an open bucket, so the presence of a key cannot be
    inferred from timing.

    A token is bound to the node's TLS identity (``derive_bucket_token``), so
    the expected tokens exist only once :meth:`bind_identity` has run for every
    certificate the node serves; until then every gated bucket is refused.
    """

    def __init__(
        self,
        *,
        private: bool,
        protected_buckets: Iterable[str],
        keys: Mapping[str, bytes],
    ) -> None:
        self.private = private
        self.protected = frozenset(protected_buckets)
        self._keys = dict(keys)
        self._tokens: dict[str, tuple[str, ...]] = {}

    def bind_identity(self, fingerprint: str) -> None:
        """Accept the tokens derived for the identity with ``fingerprint``."""
        for bucket, key in self._keys.items():
            token = derive_bucket_token(key, bucket, fingerprint)
            known = self._tokens.get(bucket, ())
            if token not in known:
                self._tokens[bucket] = (*known, token)

    def gates(self, bucket: str) -> bool:
        """Whether *bucket* requires a token on this node."""
        return self.private or bucket in self.protected

    def authorize(self, bucket: str, token: str | None) -> bool:
        """Return True when *token* authorizes *bucket*.

        A failed authorization is uniform: a missing/malformed token and an
        unprovisioned bucket take the same branch. The caller owns the refusal
        framing and the failed-token budget.
        """
        gated = self.gates(bucket)
        expected = self._tokens.get(bucket) or (_DUMMY_TOKEN,)
        provided_valid = token is not None and is_valid_bucket_token(token)
        candidate = (token if provided_valid and token is not None else _DUMMY_TOKEN).encode()
        matched = False
        for reference in expected:
            matched |= constant_time_equals(reference.encode("ascii"), candidate)
        provisioned = bucket in self._tokens
        return not gated or (provisioned and provided_valid and matched)


class RequestRateLimits:
    """All per-IP/per-(IP, bucket) budgets of one node.

    Each limiter is keyed by the peer's source (``source_key``: the IPv4 address
    or the IPv6 /64), or by ``(source, bucket)``, never by a shared
    bucket alone, so one abusive source cannot exhaust a global budget. The
    malformed-frame budget is the pre-parse gate; the failed-token budget is
    consumed only after an authorization failure.
    """

    def __init__(self, *, max_keys: int, enforce: bool = True) -> None:
        self.enforce = enforce

        def limiter(burst: float, limit: float, window: float) -> TokenBucketLimiter:
            return TokenBucketLimiter(burst, limit, window, max_keys=max_keys)

        self.ops_ip = limiter(OP_IP_BURST, OP_IP_RATE_PER_SECOND, 1.0)
        self.query_pair = limiter(QUERY_PAIR_BURST, QUERY_PAIR_LIMIT, WINDOW_SECONDS)
        self.query_ip = limiter(QUERY_IP_BURST, QUERY_IP_LIMIT, WINDOW_SECONDS)
        self.register_pair = limiter(REGISTER_PAIR_BURST, REGISTER_PAIR_LIMIT, WINDOW_SECONDS)
        self.bad_token_ip = limiter(BAD_TOKEN_IP_LIMIT, BAD_TOKEN_IP_LIMIT, WINDOW_SECONDS)
        self.bad_parse_ip = limiter(PARSE_IP_BURST, PARSE_IP_LIMIT, WINDOW_SECONDS)
        self.relay_connect_pair = limiter(RELAY_CONNECT_BURST, RELAY_CONNECT_LIMIT, WINDOW_SECONDS)
        self.relay_listen_pair = limiter(RELAY_LISTEN_BURST, RELAY_LISTEN_LIMIT, WINDOW_SECONDS)

    @staticmethod
    def ip_key(peer_ip: str) -> str:
        """Key for a per-IP budget (the address's accounting source)."""
        return source_key(peer_ip)

    @staticmethod
    def pair_key(peer_ip: str, bucket: str) -> str:
        """Key for a per-(IP, bucket) budget."""
        return f"{source_key(peer_ip)}|{bucket}"

    def limit_ok(self, limiter: TokenBucketLimiter, key: str) -> bool:
        """Consume one token, or always admit when rate limits are disabled."""
        return not self.enforce or limiter.allow(key)

    def parse_allowed(self, peer_ip: str) -> bool:
        """Whether *peer_ip* may reach the parser (pre-parse gate)."""
        return not self.enforce or self.bad_parse_ip.has_tokens(source_key(peer_ip))

    def charge_parse(self, peer_ip: str) -> None:
        """Consume one malformed-frame token (no-op when limits are disabled)."""
        if self.enforce:
            self.bad_parse_ip.allow(source_key(peer_ip))

    def allow_bad_token(self, peer_ip: str) -> bool:
        """Consume one failed-token token; True when the attempt may be answered."""
        return not self.enforce or self.bad_token_ip.allow(source_key(peer_ip))

    def bad_token_retry_after(self, peer_ip: str) -> int:
        """Seconds until the failed-token budget refills for *peer_ip*."""
        return int(self.bad_token_ip.retry_after(source_key(peer_ip)))

    def evict_stale(self) -> None:
        """Drop fully-refilled buckets (background sweep, never the request path)."""
        for limiter in (
            self.ops_ip,
            self.query_pair,
            self.query_ip,
            self.register_pair,
            self.bad_token_ip,
            self.bad_parse_ip,
            self.relay_connect_pair,
            self.relay_listen_pair,
        ):
            limiter.evict_stale()
