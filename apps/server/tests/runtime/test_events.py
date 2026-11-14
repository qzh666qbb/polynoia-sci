"""U0 Event Registry contract tests (系统总体设计 §19, §32.1).

These freeze the cross-domain event contract: ID rules, namespace ownership,
canonical hashing, forward-compatible unknown-event handling and upcasting.
"""

from __future__ import annotations

import pytest

from polynoia.runtime.events import (
    ID_PREFIXES,
    NAMESPACE_OWNER,
    REGISTRY,
    EventEnvelope,
    EventRegistry,
    EventSpec,
    Owner,
    Retention,
    Sensitivity,
    canonical_json,
    id_kind,
    namespace_of,
    new_id,
    owner_of,
    payload_hash,
)


def test_new_id_prefix_and_roundtrip() -> None:
    for kind, prefix in ID_PREFIXES.items():
        value = new_id(kind)
        assert value.startswith(prefix)
        assert id_kind(value) == kind
        # ULID body is 26 chars after the prefix
        assert len(value) == len(prefix) + 26


def test_new_id_unique_and_ordered() -> None:
    ids = [new_id("run") for _ in range(50)]
    assert len(set(ids)) == 50
    # ULID lexicographic order == creation order within the same millisecond+
    assert ids == sorted(ids)


def test_new_id_unknown_kind_raises() -> None:
    with pytest.raises(KeyError):
        new_id("not_a_kind")


def test_namespace_and_owner_mapping() -> None:
    assert namespace_of("runtime.run_started") == "runtime"
    assert owner_of("runtime.run_started") is Owner.RUNTIME
    assert owner_of("governance.policy_evaluated") is Owner.GOVERNANCE
    assert owner_of("release.denied") is Owner.RELEASE_GATE
    # every namespace has exactly one owner
    assert set(NAMESPACE_OWNER) == {
        "conversation",
        "governance",
        "projection",
        "runtime",
        "workspace",
        "mediation",
        "guidance",
        "release",
    }


def test_malformed_event_type_raises() -> None:
    with pytest.raises(ValueError):
        namespace_of("no_namespace")
    with pytest.raises(ValueError):
        namespace_of(".leading_dot")


def test_canonical_json_is_order_independent() -> None:
    a = canonical_json({"b": 1, "a": 2})
    b = canonical_json({"a": 2, "b": 1})
    assert a == b == '{"a":2,"b":1}'


def test_payload_hash_stable_and_prefixed() -> None:
    h1 = payload_hash({"x": [1, 2], "y": "z"})
    h2 = payload_hash({"y": "z", "x": [1, 2]})
    assert h1 == h2
    assert h1.startswith("sha256:")
    assert len(h1) == len("sha256:") + 64
    assert payload_hash({"x": 1}) != payload_hash({"x": 2})


def test_envelope_to_dict_shape() -> None:
    env = EventEnvelope(
        event_type="runtime.run_started",
        aggregate_type="runtime_run",
        aggregate_id=new_id("run"),
        aggregate_seq=1,
        actor_principal_id=new_id("principal"),
        payload={"run_id": "r", "root_run_id": "r", "conv_id": "c"},
        correlation_id=new_id("trace"),
    )
    d = env.to_dict()
    # §19.1 required keys present
    for key in (
        "event_id",
        "event_type",
        "schema_version",
        "aggregate_type",
        "aggregate_id",
        "aggregate_seq",
        "global_seq",
        "actor_principal_id",
        "causation_event_id",
        "correlation_id",
        "idempotency_key",
        "payload_ref",
        "payload_hash",
        "occurred_at",
        "recorded_at",
    ):
        assert key in d
    assert d["event_id"].startswith("evt_")
    assert d["global_seq"] is None  # assigned by EventStore in U2


def test_registry_seeded_and_owners_consistent() -> None:
    # every seeded spec's owner matches its namespace owner
    for et in REGISTRY.types():
        spec = REGISTRY.get(et)
        assert spec is not None
        assert spec.owner is owner_of(et)
    # representative types from §19.2 exist
    for et in (
        "conversation.message_created",
        "governance.deletion_epoch_advanced",
        "runtime.run_started",
        "runtime.wait_entered",
        "runtime.effect_unknown",
        "workspace.git_commit_recorded",
        "mediation.intervention_queued",
        "release.allowed",
        "release.redacted",
        "release.denied",
    ):
        assert REGISTRY.is_known(et), et


def test_spec_rejects_foreign_owner() -> None:
    with pytest.raises(ValueError):
        EventSpec(
            event_type="runtime.run_started",
            owner=Owner.GOVERNANCE,  # wrong: runtime namespace owned by RUNTIME
            schema_version=1,
            payload_schema={},
        )


def test_duplicate_registration_raises() -> None:
    reg = EventRegistry()
    spec = EventSpec(
        event_type="runtime.run_started",
        owner=Owner.RUNTIME,
        schema_version=1,
        payload_schema={},
    )
    reg.register(spec)
    with pytest.raises(ValueError):
        reg.register(spec)


def test_unknown_event_ignorable_but_recordable() -> None:
    # §19.3: unknown types must not crash a consumer
    assert REGISTRY.get("runtime.some_future_event") is None
    assert not REGISTRY.is_known("runtime.some_future_event")
    payload = {"novel_field": 123}
    # upgrade passes unknown payload through unchanged
    assert REGISTRY.upgrade_payload("runtime.some_future_event", payload, 1) == payload


def test_upcaster_migrates_versions() -> None:
    reg = EventRegistry()

    def up_v1_to_v2(payload: dict, from_version: int) -> dict:
        out = dict(payload)
        out["root_run_id"] = out.get("run_id")  # new required field in v2
        return out

    reg.register(
        EventSpec(
            event_type="runtime.run_started",
            owner=Owner.RUNTIME,
            schema_version=2,
            payload_schema={"run_id": "str", "root_run_id": "str"},
            upcasters={1: up_v1_to_v2},
        )
    )
    upgraded = reg.upgrade_payload("runtime.run_started", {"run_id": "r1"}, 1)
    assert upgraded == {"run_id": "r1", "root_run_id": "r1"}
    # already-current payload is untouched
    assert reg.upgrade_payload("runtime.run_started", {"run_id": "r2"}, 2) == {"run_id": "r2"}


def test_by_owner_partitions() -> None:
    runtime_events = REGISTRY.by_owner(Owner.RUNTIME)
    assert runtime_events
    assert all(s.owner is Owner.RUNTIME for s in runtime_events)
    assert all(namespace_of(s.event_type) == "runtime" for s in runtime_events)


def test_sensitive_events_marked() -> None:
    # message bodies / memory carry user content → SENSITIVE
    assert REGISTRY.get("conversation.message_created").sensitivity is Sensitivity.SENSITIVE
    assert REGISTRY.get("projection.memory_created").sensitivity is Sensitivity.SENSITIVE
    # release decisions are audit-retained, never recoverable body
    assert REGISTRY.get("release.denied").retention is Retention.AUDIT