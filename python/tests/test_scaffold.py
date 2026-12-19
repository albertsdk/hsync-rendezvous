"""Rdv/1 protocol model + routing + token tests."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from pydantic import ValidationError
from rdv_response import RdvResponse

from hsync_rendezvous.protocol.frames import (
    CAPACITY_MAX,
    CID_PATTERN,
    RdvAck,
    RdvPeer,
    RdvQuery,
    RdvRegister,
)

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"

# A canonical SHA-256 certificate fingerprint (the value a pin compares).
FP = "aabbccddeeff00112233445566778899aabbccddeeff00112233445566778899"


def _load_fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def test_fixtures_match_boot1_models() -> None:
    """The shared SSOT fixtures must validate against the rdv/1 models."""
    assert RdvRegister.model_validate(_load_fixture("rendezvous-register.json"))
    assert RdvQuery.model_validate(_load_fixture("rendezvous-query.json"))
    assert RdvAck.model_validate(_load_fixture("rendezvous-ack.json"))
    assert RdvResponse.model_validate(_load_fixture("rendezvous-response.json"))


from hsync_rendezvous.core.ratelimit import TokenBucketLimiter
from hsync_rendezvous.core.routing import PeerRecord, RoutingTable
from hsync_rendezvous.core.tokens import derive_bucket_token, verify_bucket_token

CID = "A1b2C3d4E5f6G7h8I9j0K"
NODE_FP = "sha256:" + "ab" * 32  # the identity the tested node serves


def test_cid_pattern_matches_boot1_spec() -> None:
    """CID shape is the hsync-common SSOT, pinned to the documented rdv/1 value.

    ``CID_PATTERN`` is imported from ``hsync_common.models.event`` : this
    test fails if an upstream change silently alters the documented wire shape.
    """
    assert CID_PATTERN == r"^[A-Za-z0-9]{21}$"
    assert re.fullmatch(CID_PATTERN, CID)
    assert re.fullmatch(CID_PATTERN, "A" * 20) is None
    assert re.fullmatch(CID_PATTERN, "A" * 22) is None


def test_bucket_uses_canonical_hsync_name_rule() -> None:
    """``bucket`` accepts the canonical HSYNC name and rejects everything else."""
    register = {
        "protocol_version": "rdv/1",
        "type": "register",
        "cid": CID,
        "cert_fp": FP,
        "version": "1.0.0",
    }
    for good in ("shared", "a", "my-bucket_1", "b" * 63):
        assert RdvRegister(**register, bucket=good).bucket == good
    for bad in ("", "-lead", "trail-", "has space", "dot.name", "a" * 64):
        with pytest.raises(ValueError):
            RdvRegister(**register, bucket=bad)

    # query carries the same domain (no cid / cert_fp)
    assert RdvQuery(protocol_version="rdv/1", type="query", bucket="shared").bucket == "shared"
    with pytest.raises(ValueError):
        RdvQuery(protocol_version="rdv/1", type="query", bucket="has space")

    # RdvPeer is validated on the same rule
    with pytest.raises(ValueError):
        RdvPeer(
            cid=CID,
            endpoints=[{"proto": "tcp", "host": "198.51.100.7", "port": 443}],
            cert_fp=FP,
            bucket="has space",
            version="1.0.0",
        )


def test_register_accepts_valid_and_rejects_unknown_fields() -> None:
    ok = RdvRegister(
        protocol_version="rdv/1",
        type="register",
        cid=CID,
        bucket="shared",
        group="home",
        cert_fp=FP,
        version="1.0.0",
        endpoints=[{"proto": "tcp", "host": "198.51.100.7", "port": 443}],
    )
    assert ok.cid == CID
    assert ok.type == "register"

    # The schema must reject any targeted/unknown field (agnostic).
    try:
        RdvRegister(
            protocol_version="rdv/1",
            type="register",
            cid=CID,
            bucket="shared",
            cert_fp=FP,
            version="1.0.0",
            file_search="photo.jpg",  # type: ignore[call-arg]
        )
    except ValueError:
        pass
    else:  # pragma: no cover - expected to raise
        raise AssertionError("unknown field must be rejected")


def test_capacity_hint_domain_bounds() -> None:
    """The advisory capacity hint is 0..32 (0 = not a seeder); 33 is rejected."""
    register = {
        "protocol_version": "rdv/1",
        "type": "register",
        "cid": CID,
        "bucket": "shared",
        "cert_fp": FP,
        "version": "1.0.0",
    }
    assert RdvRegister(**register).capacity == 0  # absent → 0
    assert RdvRegister(**register, capacity=CAPACITY_MAX).capacity == CAPACITY_MAX
    with pytest.raises(ValueError):
        RdvRegister(**register, capacity=CAPACITY_MAX + 1)

    peer = {
        "cid": CID,
        "endpoints": [{"proto": "tcp", "host": "198.51.100.7", "port": 443}],
        "cert_fp": FP,
        "bucket": "shared",
        "version": "1.0.0",
    }
    assert RdvPeer(**peer).capacity == 0  # absent → 0
    assert RdvPeer(**peer, capacity=CAPACITY_MAX).capacity == CAPACITY_MAX
    with pytest.raises(ValueError):
        RdvPeer(**peer, capacity=CAPACITY_MAX + 1)


def test_election_advertisement_domain_bounds() -> None:
    """The advertised election values are validated, never silently coerced.

    Defaults (absent keys): not serving, no pin, bidirectional. The vocabulary
    carries no timestamp: the client election never reads a clock, so the node
    relays flags and the sync direction only.
    """
    register = {
        "protocol_version": "rdv/1",
        "type": "register",
        "cid": CID,
        "bucket": "shared",
        "cert_fp": FP,
        "version": "1.0.0",
    }
    default = RdvRegister(**register)
    assert default.server_ready is False
    assert default.prefer_master is False
    assert default.never_master is False
    assert default.inbound is False
    assert default.epoch == 0
    assert default.sync_direction == "bidirectional"

    advertised = RdvRegister(
        **register,
        server_ready=True,
        prefer_master=True,
        sync_direction="upload-only",
    )
    assert advertised.server_ready is True
    assert advertised.prefer_master is True
    assert advertised.sync_direction == "upload-only"
    assert RdvRegister(**register, epoch=7).epoch == 7
    with pytest.raises(ValueError):
        RdvRegister(**register, epoch=-1)

    # pydantic's lax mode coerces 1/0 to bool; the client mirror is the strict
    # side of the contract (it rejects both before sending), so a value that
    # reaches the node is either valid or rejected.
    assert RdvRegister(**register, server_ready=1).server_ready is True

    for bad in (
        {"server_ready": None},
        {"sync_direction": "sideways"},
    ):
        with pytest.raises(ValueError):
            RdvRegister(**register, **bad)

    peer = {
        "cid": CID,
        "endpoints": [{"proto": "tcp", "host": "198.51.100.7", "port": 443}],
        "cert_fp": FP,
        "bucket": "shared",
        "version": "1.0.0",
    }
    assert RdvPeer(**peer).never_master is False
    assert RdvPeer(**peer, never_master=True).never_master is True
    with pytest.raises(ValueError):
        RdvPeer(**peer, sync_direction="sideways")


def test_bucket_token_derivation_and_verify() -> None:
    key = b"supersecret"
    token = derive_bucket_token(key, "shared", NODE_FP)
    assert len(token) == 64
    assert token == derive_bucket_token(key, "shared", NODE_FP)  # deterministic
    assert token != derive_bucket_token(key, "other", NODE_FP)  # bucket-scoped
    assert verify_bucket_token(token, token) is True
    assert verify_bucket_token(token, None) is False
    assert verify_bucket_token(token, "0" * 64) is False
    assert verify_bucket_token(token, "short") is False


def test_bucket_token_wire_grammar_is_64_lowercase_hex() -> None:
    """The token domain is fixed by the key-derivation contract, so the wire
    models reject anything else as an invalid frame (the failure mode of a
    non-derivable token is "malformed", never a per-IP failed-token attempt).
    """
    register = {
        "protocol_version": "rdv/1",
        "type": "register",
        "cid": CID,
        "bucket": "shared",
        "cert_fp": FP,
        "version": "1.0.0",
    }
    good = "0123456789abcdef" * 4
    assert RdvRegister(**register, bucket_token=good).bucket_token == good
    assert (
        RdvQuery(
            protocol_version="rdv/1", type="query", bucket="shared", bucket_token=good
        ).bucket_token
        == good
    )
    for bad in ("", "z" * 64, "A" * 64, "a" * 63, "a" * 65, "a" * 31 + "\n"):
        with pytest.raises(ValueError):
            RdvRegister(**register, bucket_token=bad)
        with pytest.raises(ValueError):
            RdvQuery(protocol_version="rdv/1", type="query", bucket="shared", bucket_token=bad)


def test_connected_advisory_bound_is_bounded() -> None:
    """The advisory connected count is a small non-negative JSON integer."""
    register = {
        "protocol_version": "rdv/1",
        "type": "register",
        "cid": CID,
        "bucket": "shared",
        "cert_fp": FP,
        "version": "1.0.0",
    }
    assert RdvRegister(**register).connected is None
    assert RdvRegister(**register, connected=7).connected == 7
    assert RdvRegister(**register, connected=2**53).connected == 2**53
    for bad in (-1, 2**53 + 1):
        with pytest.raises(ValueError):
            RdvRegister(**register, connected=bad)


def test_routing_table_upsert_prune_sample() -> None:
    table = RoutingTable()
    # deterministic: record A expires at 2000, record B at 3000
    table.upsert(
        PeerRecord(
            cid=CID,
            bucket="shared",
            group=None,
            ip="198.51.100.7",
            cert_fp=FP,
            version="1.0.0",
            endpoints=(),
            expires_at=2000.0,
        )
    )
    table.upsert(
        PeerRecord(
            cid="Zz9y8Xx7Ww6Vv5Uu4Tt3Ss2R",
            bucket="shared",
            group=None,
            ip="198.51.100.8",
            cert_fp=FP,
            version="1.0.0",
            endpoints=(),
            expires_at=3000.0,
        )
    )
    assert len(table.sample("shared", limit=10, now=1000.0)) == 2
    assert table.count("shared") == 2
    assert table.prune(now=2500.0) == 1  # only A expired
    assert table.count("shared") == 1
    assert table.prune(now=3500.0) == 1  # B expired too
    assert table.count("shared") == 0


def test_cid_index_keeps_one_key_per_record_until_a_second_group() -> None:
    """The ``(cid, bucket)`` index holds the key itself, not a one-element set.

    A set per record is pure per-record overhead (the common case is one group);
    it is promoted only when the same CID registers a second group of the same
    bucket, and collapsed back to a single key once one record leaves.
    """
    table = RoutingTable()
    table.upsert(
        PeerRecord(
            cid=CID,
            bucket="shared",
            group="home",
            ip="198.51.100.7",
            cert_fp=FP,
            version="1.0.0",
            endpoints=(),
        )
    )
    assert isinstance(table._by_cid[(CID, "shared")], tuple)

    table.upsert(
        PeerRecord(
            cid=CID,
            bucket="shared",
            group="work",
            ip="198.51.100.8",
            cert_fp=FP,
            version="1.0.0",
            endpoints=(),
        )
    )
    assert isinstance(table._by_cid[(CID, "shared")], set)

    table.remove(CID, "shared", source_ip="198.51.100.7")
    assert isinstance(table._by_cid[(CID, "shared")], tuple)
    assert table.source_ips(CID, "shared") == ["198.51.100.8"]

    table.remove(CID, "shared", source_ip="198.51.100.8")
    assert (CID, "shared") not in table._by_cid


def test_group_index_keeps_one_key_until_a_second_peer() -> None:
    """A singleton group stores the key itself; a list appears only on collision.

    ``_by_group`` is the table's largest secondary index. Paying a list (plus a
    position entry) for the common one-peer group is pure overhead; the compact
    form must promote on the second peer and collapse again on removal.
    """
    other_cid = "Zz9y8Xx7Ww6Vv5Uu4Tt3Ss2R"
    table = RoutingTable()
    first = PeerRecord(
        cid=CID,
        bucket="shared",
        group="home",
        ip="198.51.100.7",
        cert_fp=FP,
        version="1.0.0",
        endpoints=(),
    )
    second = PeerRecord(
        cid=other_cid,
        bucket="shared",
        group="home",
        ip="198.51.100.8",
        cert_fp=FP,
        version="1.0.0",
        endpoints=(),
    )

    table.upsert(first)
    assert isinstance(table._by_group[("shared", "home")], tuple)
    assert table._pos == {}

    table.upsert(second)
    assert isinstance(table._by_group[("shared", "home")], list)
    assert len(table._by_group[("shared", "home")]) == 2
    assert table._pos[(CID, "shared", "home")] == 0
    assert table._pos[(other_cid, "shared", "home")] == 1

    assert {record.cid for record in table.sample("shared", "home", limit=10)} == {
        CID,
        other_cid,
    }

    table.remove(CID, "shared")
    assert isinstance(table._by_group[("shared", "home")], tuple)
    assert table._by_group[("shared", "home")] == (other_cid, "shared", "home")
    assert table._pos == {}
    assert [record.cid for record in table.sample("shared", "home", limit=10)] == [other_cid]

    table.remove(other_cid, "shared")
    assert ("shared", "home") not in table._by_group


def test_group_cap_applies_while_the_entry_is_a_singleton() -> None:
    """The per-group ceiling counts the compact singleton as one member."""
    table = RoutingTable(max_records_per_group=1)
    base = PeerRecord(
        cid=CID,
        bucket="shared",
        group="home",
        ip="198.51.100.7",
        cert_fp=FP,
        version="1.0.0",
        endpoints=(),
    )
    other = PeerRecord(
        cid="Zz9y8Xx7Ww6Vv5Uu4Tt3Ss2R",
        bucket="shared",
        group="home",
        ip="198.51.100.8",
        cert_fp=FP,
        version="1.0.0",
        endpoints=(),
    )
    assert table.upsert(base) is True
    assert table.upsert(other) is False
    assert table.count("shared", "home") == 1


def test_mass_rebuild_keeps_a_singleton_and_a_list_shape() -> None:
    """The bulk prune rebuild reproduces the compact shape for every survivor."""
    table = RoutingTable()
    alive_singleton = PeerRecord(
        cid=CID,
        bucket="shared",
        group="a",
        ip="198.51.100.1",
        cert_fp=FP,
        version="1.0.0",
        endpoints=(),
        expires_at=200.0,
    )
    alive_first = PeerRecord(
        cid="B" * 21,
        bucket="shared",
        group="b",
        ip="198.51.100.2",
        cert_fp=FP,
        version="1.0.0",
        endpoints=(),
        expires_at=200.0,
    )
    alive_second = PeerRecord(
        cid="C" * 21,
        bucket="shared",
        group="b",
        ip="198.51.100.3",
        cert_fp=FP,
        version="1.0.0",
        endpoints=(),
        expires_at=200.0,
    )
    expired = [
        PeerRecord(
            cid=chr(ord("D") + index) * 21,
            bucket="shared",
            group="c",
            ip=f"198.51.100.{10 + index}",
            cert_fp=FP,
            version="1.0.0",
            endpoints=(),
            expires_at=100.0,
        )
        for index in range(3)
    ]
    for record in (alive_singleton, alive_first, alive_second, *expired):
        assert table.upsert(record) is True

    assert table.prune(now=150.0) == 3

    assert isinstance(table._by_group[("shared", "a")], tuple)
    assert isinstance(table._by_group[("shared", "b")], list)
    assert len(table._by_group[("shared", "b")]) == 2
    assert set(table._pos) == {
        (alive_first.cid, "shared", "b"),
        (alive_second.cid, "shared", "b"),
    }


def test_group_swap_remove_keeps_positions_and_collapses() -> None:
    """A middle removal swaps the tail into the hole; the last removal collapses."""
    table = RoutingTable()
    records = [
        PeerRecord(
            cid=cid,
            bucket="shared",
            group="home",
            ip=f"198.51.100.{index + 1}",
            cert_fp=FP,
            version="1.0.0",
            endpoints=(),
        )
        for index, cid in enumerate((CID, "B" * 21, "C" * 21))
    ]
    for record in records:
        assert table.upsert(record) is True
    first, middle, last = records
    first_key = (first.cid, "shared", "home")
    middle_key = (middle.cid, "shared", "home")
    last_key = (last.cid, "shared", "home")
    assert table._pos == {first_key: 0, middle_key: 1, last_key: 2}

    table._drop(middle_key)
    assert table._by_group[("shared", "home")] == [first_key, last_key]
    assert table._pos == {first_key: 0, last_key: 1}

    table._drop(last_key)
    assert table._by_group[("shared", "home")] == first_key
    assert table._pos == {}


def test_token_bucket_burst_then_sustained() -> None:
    lim = TokenBucketLimiter(capacity=10, refill=5, window=60.0)
    now = 1000.0
    # burst: the full capacity is consumable at once
    assert all(lim.allow("a", now + i) for i in range(10))
    assert lim.allow("a", now + 10) is False  # exhausted
    # sustained: exactly 5 tokens have refilled after one window
    assert lim.allow("a", now + 60) is True
    assert lim.retry_after("a") >= 1


@pytest.mark.parametrize("host", ["198.51.100.7", "peer.example", "2001:db8::1", "[2001:db8::1]"])
def test_register_accepts_dialable_endpoint_hosts(host: str) -> None:
    frame = _load_fixture("rendezvous-register.json")
    frame["endpoints"] = [{"proto": "tcp", "host": host, "port": 443}]
    assert RdvRegister.model_validate(frame).endpoints[0].host == host


@pytest.mark.parametrize(
    "host", ["", "..\\..", "../elsewhere", "a b", "a\x00b", "999.1.1.1", "a..b", "x" * 64]
)
def test_register_rejects_non_dialable_endpoint_hosts(host: str) -> None:
    frame = _load_fixture("rendezvous-register.json")
    frame["endpoints"] = [{"proto": "tcp", "host": host, "port": 443}]
    with pytest.raises(ValidationError):
        RdvRegister.model_validate(frame)


@pytest.mark.parametrize("cert_fp", ["", "f", "AA:BB", "not-a-fingerprint", "sha256:zz"])
def test_register_rejects_a_malformed_certificate_fingerprint(cert_fp: str) -> None:
    frame = _load_fixture("rendezvous-register.json")
    frame["cert_fp"] = cert_fp
    with pytest.raises(ValidationError):
        RdvRegister.model_validate(frame)


def test_peer_certificate_fingerprint_uses_the_same_grammar() -> None:
    peer = _load_fixture("rendezvous-response.json")["peers"][0]
    peer["cert_fp"] = "sha256:" + FP.replace(":", "").lower()
    assert RdvPeer.model_validate(peer)
    peer["cert_fp"] = "AA:BB"
    with pytest.raises(ValidationError):
        RdvPeer.model_validate(peer)


def test_sample_terminates_when_active_records_are_fewer_than_the_limit() -> None:
    """A partly-expired group must not spin the rejection loop (remote DoS).

    Regression: with ``n < 4 * limit`` keys and fewer than ``limit`` active
    records, the old ``len(chosen) < budget`` guard was unreachable (only ``n``
    distinct indices exist), so the query looped forever at 100% CPU — a
    79-peer group with 11 live peers pinned the node from a single query.
    """
    table = RoutingTable()
    now = 1000.0
    for i in range(79):
        table.upsert(
            PeerRecord(
                cid=f"Peer{i:017d}",
                bucket="shared",
                group=None,
                ip="198.51.100.7",
                cert_fp=FP,
                version="1.0.0",
                endpoints=(),
                expires_at=now + (60.0 if i < 11 else -1.0),
            )
        )
    assert table.count("shared") == 79

    real = table._randbelow
    draws = 0

    def bounded(n: int) -> int:
        nonlocal draws
        draws += 1
        if draws > 100:  # would only happen in the old unbounded loop
            raise AssertionError("sample exceeded its rejection budget (spin)")
        return real(n)

    table._randbelow = bounded  # type: ignore[method-assign]
    sampled = table.sample("shared", limit=20, now=now)
    table._randbelow = real  # type: ignore[method-assign]

    assert len(sampled) == 11  # the linear fallback serves the short case
    assert draws <= 100  # 80 rejection attempts + <= 20 shuffle draws
