# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""Characterization tests for the handler's authorization and rate-limit policies."""

from __future__ import annotations

from hsync_common.protocol.rdv_tokens import derive_bucket_token

from hsync_rendezvous.core.handler_policy import (
    BAD_TOKEN_IP_LIMIT,
    PARSE_IP_BURST,
    AuthorizationPolicy,
    RequestRateLimits,
)

BUCKET = "shared"
KEY = "kshared"
NODE_FP = "sha256:" + "ab" * 32
OTHER_NODE_FP = "sha256:" + "cd" * 32
TOKEN = derive_bucket_token(KEY.encode("utf-8"), BUCKET, NODE_FP)
IP = "198.51.100.7"


class TestAuthorizationPolicy:
    def test_open_node_admits_an_open_bucket_without_a_token(self):
        policy = AuthorizationPolicy(private=False, protected_buckets=(), keys={})
        assert policy.gates(BUCKET) is False
        assert policy.authorize(BUCKET, None) is True

    def test_protected_bucket_requires_the_derived_token(self):
        policy = AuthorizationPolicy(
            private=False,
            protected_buckets=(BUCKET,),
            keys={BUCKET: KEY.encode("utf-8")},
        )
        policy.bind_identity(NODE_FP)
        assert policy.gates(BUCKET) is True
        assert policy.authorize(BUCKET, TOKEN) is True
        assert policy.authorize(BUCKET, None) is False
        assert policy.authorize(BUCKET, "0" * len(TOKEN)) is False

    def test_private_node_gates_every_bucket_including_unkeyed_ones(self):
        policy = AuthorizationPolicy(
            private=True,
            protected_buckets=(),
            keys={BUCKET: KEY.encode("utf-8")},
        )
        policy.bind_identity(NODE_FP)
        assert policy.gates("other") is True
        assert policy.authorize(BUCKET, TOKEN) is True
        assert policy.authorize("other", TOKEN) is False
        assert policy.authorize("other", None) is False

    def test_a_token_for_another_node_identity_is_refused(self):
        policy = AuthorizationPolicy(
            private=False, protected_buckets=(BUCKET,), keys={BUCKET: KEY.encode("utf-8")}
        )
        policy.bind_identity(NODE_FP)
        foreign = derive_bucket_token(KEY.encode("utf-8"), BUCKET, OTHER_NODE_FP)
        assert policy.authorize(BUCKET, foreign) is False

    def test_every_bound_identity_is_accepted(self):
        policy = AuthorizationPolicy(
            private=False, protected_buckets=(BUCKET,), keys={BUCKET: KEY.encode("utf-8")}
        )
        policy.bind_identity(NODE_FP)
        policy.bind_identity(OTHER_NODE_FP)
        policy.bind_identity(NODE_FP)  # idempotent
        assert policy.authorize(BUCKET, TOKEN) is True
        other = derive_bucket_token(KEY.encode("utf-8"), BUCKET, OTHER_NODE_FP)
        assert policy.authorize(BUCKET, other) is True

    def test_a_gated_bucket_is_refused_before_any_identity_is_bound(self):
        policy = AuthorizationPolicy(
            private=False, protected_buckets=(BUCKET,), keys={BUCKET: KEY.encode("utf-8")}
        )
        assert policy.authorize(BUCKET, TOKEN) is False


class TestRequestRateLimits:
    def test_disabled_limits_admit_and_do_not_charge(self):
        limits = RequestRateLimits(max_keys=8, enforce=False)
        assert limits.parse_allowed(IP) is True
        limits.charge_parse(IP)
        assert limits.limit_ok(limits.ops_ip, IP) is True
        assert limits.allow_bad_token(IP) is True

    def test_the_parse_gate_closes_after_the_malformed_frame_burst(self):
        limits = RequestRateLimits(max_keys=8)
        for _ in range(PARSE_IP_BURST):
            assert limits.parse_allowed(IP) is True
            limits.charge_parse(IP)
        assert limits.parse_allowed(IP) is False

    def test_the_failed_token_budget_closes_and_reports_a_retry(self):
        limits = RequestRateLimits(max_keys=8)
        for _ in range(BAD_TOKEN_IP_LIMIT):
            assert limits.allow_bad_token(IP) is True
        assert limits.allow_bad_token(IP) is False
        assert limits.bad_token_retry_after(IP) >= 1
