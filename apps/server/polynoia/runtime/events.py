"""U0 Event Registry — the cross-domain event contract (系统总体设计 §19).

This module freezes the *contract* for typed domain events before any Runtime
Ledger persistence lands (U2). It is deliberately storage-free: it defines

* ID prefixes and correlation rules (§19.1, §8),
* the ``EventEnvelope`` wire shape (§19.1),
* namespace ownership (§19.2) — each namespace has exactly one fact owner,
* the ``EventRegistry`` where every event type declares owner / schema version /
  payload schema / sensitivity / retention / ordering key / idempotency rule /
  allowed consumers / upcaster / UI projection (§19.3),
* canonical serialization + SHA-256 so U2 can hash envelopes deterministically.

Design invariants honoured here:
* Unknown event types are *ignorable but recordable* — a consumer never crashes
  on an unregistered type or on新增 payload fields (§19.3).
* Ordering is per-aggregate monotonic ``aggregate_seq``; nothing depends on WS
  arrival order (§19.4).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from ulid import ULID as _ULID

# ── ID rules (§19.1, §8) ──────────────────────────────────────────────
#
# Every durable object carries a prefixed ULID so the kind is readable at a
# glance and lexicographic order == creation order. The prefix is part of the
# contract; consumers may parse it but MUST NOT rely on it for authorization.

ID_PREFIXES: dict[str, str] = {
    "event": "evt_",
    "run": "run_",
    "branch": "br_",
    "attempt": "att_",
    "principal": "principal_",
    "trace": "trace_",
    "idempotency": "idem_",
    "blob": "blob_",
    "policy_evaluation": "pe_",
    "projection": "proj_",
    "checkpoint": "ckpt_",
    "wait": "wait_",
    "effect": "eff_",
    "lease": "lease_",
    "deletion_action": "del_",
    "deletion_request": "dlq_",
    "release_decision": "rel_",
    "intervention": "iv_",
    "mediator_session": "ms_",
    "evidence": "evd_",
    "interaction_checkpoint": "icp_",
    "mediator_utterance": "mu_",
    "guidance_request": "greq_",
    "guidance_response": "gres_",
    "voice_confirmation": "vc_",
    "sandbox_binding": "sbx_",
}


def new_id(kind: str) -> str:
    """Mint a prefixed ULID for ``kind`` (a key of :data:`ID_PREFIXES`)."""
    try:
        prefix = ID_PREFIXES[kind]
    except KeyError:  # pragma: no cover - programmer error
        raise KeyError(f"unknown id kind {kind!r}; add it to ID_PREFIXES") from None
    return f"{prefix}{_ULID()}"


def new_ulid() -> str:
    """Bare ULID (no prefix) — matches ``domain.entities.new_ulid``."""
    return str(_ULID())


def id_kind(value: str) -> str | None:
    """Return the kind whose prefix matches ``value``, or None."""
    for kind, prefix in ID_PREFIXES.items():
        if value.startswith(prefix):
            return kind
    return None


# ── Namespace ownership (§19.2) ───────────────────────────────────────
#
# One authoritative fact owner per namespace. This is the single source of
# truth referenced by the API-ownership and权威对象矩阵 tables in the master
# design; no module may write facts into a namespace it does not own.


class Owner(StrEnum):
    TURN_MANAGER = "TurnManager"
    GOVERNANCE = "GovernanceService"
    PROJECTION = "ProjectionService"
    RUNTIME = "RuntimeCoordinator"
    ARTIFACT_WORKSPACE = "ArtifactWorkspace"
    MEDIATION = "MediationService"
    RELEASE_GATE = "ReleaseGate"


NAMESPACE_OWNER: dict[str, Owner] = {
    "conversation": Owner.TURN_MANAGER,
    "governance": Owner.GOVERNANCE,
    "projection": Owner.PROJECTION,
    "runtime": Owner.RUNTIME,
    "workspace": Owner.ARTIFACT_WORKSPACE,
    "mediation": Owner.MEDIATION,
    "guidance": Owner.MEDIATION,
    "release": Owner.RELEASE_GATE,
}


def namespace_of(event_type: str) -> str:
    """``runtime.run_started`` → ``runtime``. Raises on malformed types."""
    head, sep, _ = event_type.partition(".")
    if not sep or not head:
        raise ValueError(f"event_type must be '<namespace>.<name>': {event_type!r}")
    return head


def owner_of(event_type: str) -> Owner:
    ns = namespace_of(event_type)
    try:
        return NAMESPACE_OWNER[ns]
    except KeyError:  # pragma: no cover - unknown namespace
        raise KeyError(f"no owner registered for namespace {ns!r}") from None


# ── Sensitivity / retention (§19.3) ───────────────────────────────────


class Sensitivity(StrEnum):
    PUBLIC = "public"  # safe to project to any authorized client
    INTERNAL = "internal"  # operational metadata, no user content
    SENSITIVE = "sensitive"  # may carry user content / PII


class Retention(StrEnum):
    AUDIT = "audit"  # keep minimal tombstone + proof, never recoverable body
    STANDARD = "standard"  # normal durable retention
    EPHEMERAL = "ephemeral"  # may be pruned aggressively


# ── EventEnvelope (§19.1) ─────────────────────────────────────────────


def _utcnow_iso() -> str:
    return datetime.now(UTC).isoformat()


@dataclass
class EventEnvelope:
    """The universal event wrapper (§19.1).

    ``payload`` is carried inline here for convenience; U2 may externalize large
    payloads to ``payload_ref`` + ``payload_hash``. The canonical hash always
    covers the payload so a ref and its inline form hash identically.
    """

    event_type: str
    aggregate_type: str
    aggregate_id: str
    aggregate_seq: int
    actor_principal_id: str
    payload: dict[str, Any] = field(default_factory=dict)
    event_id: str = field(default_factory=lambda: new_id("event"))
    schema_version: int = 1
    global_seq: int | None = None  # assigned by the EventStore on append (U2)
    causation_event_id: str | None = None
    correlation_id: str | None = None
    idempotency_key: str | None = None
    payload_ref: str | None = None
    payload_hash: str | None = None
    occurred_at: str = field(default_factory=_utcnow_iso)
    recorded_at: str = field(default_factory=_utcnow_iso)

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "event_type": self.event_type,
            "schema_version": self.schema_version,
            "aggregate_type": self.aggregate_type,
            "aggregate_id": self.aggregate_id,
            "aggregate_seq": self.aggregate_seq,
            "global_seq": self.global_seq,
            "actor_principal_id": self.actor_principal_id,
            "causation_event_id": self.causation_event_id,
            "correlation_id": self.correlation_id,
            "idempotency_key": self.idempotency_key,
            "payload_ref": self.payload_ref,
            "payload_hash": self.payload_hash,
            "occurred_at": self.occurred_at,
            "recorded_at": self.recorded_at,
            "payload": self.payload,
        }


def canonical_json(payload: Mapping[str, Any]) -> str:
    """Deterministic JSON: sorted keys, no whitespace, ensure_ascii=False.

    This is the canonical form hashed for ``payload_hash`` and used by U2's
    envelope dedup. Two semantically equal payloads MUST serialize identically.
    """
    return json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )


def payload_hash(payload: Mapping[str, Any]) -> str:
    """``sha256:<hex>`` over the canonical JSON of ``payload``."""
    digest = hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()
    return f"sha256:{digest}"


# ── EventSpec + Registry (§19.3) ──────────────────────────────────────

# An upcaster migrates an older payload to the current schema version. It takes
# (payload, from_version) and returns the upgraded payload. Registered per type.
Upcaster = Callable[[dict[str, Any], int], dict[str, Any]]


@dataclass(frozen=True)
class EventSpec:
    """Everything the registry must declare for one event type (§19.3)."""

    event_type: str
    owner: Owner
    schema_version: int
    payload_schema: Mapping[str, str]  # field name → coarse type tag
    sensitivity: Sensitivity = Sensitivity.INTERNAL
    retention: Retention = Retention.STANDARD
    ordering_key: str = "aggregate_id"
    idempotency_rule: str = "event_id"
    allowed_consumers: tuple[str, ...] = ()
    ui_projection: str | None = None
    upcasters: Mapping[int, Upcaster] = field(default_factory=dict)

    def __post_init__(self) -> None:
        # Ownership is derived from the namespace, never hand-assigned, so a
        # spec can never claim a foreign owner (§6.3 禁止的重复实现).
        expected = owner_of(self.event_type)
        if self.owner is not expected:
            raise ValueError(
                f"{self.event_type}: owner {self.owner} != namespace owner {expected}"
            )


class EventRegistry:
    """In-process registry of event contracts.

    Unknown types are *ignorable but recordable*: :meth:`get` returns None and
    :meth:`upgrade_payload` passes the payload through unchanged, so a consumer
    can log-and-skip rather than crash (§19.3).
    """

    def __init__(self) -> None:
        self._specs: dict[str, EventSpec] = {}

    def register(self, spec: EventSpec) -> None:
        if spec.event_type in self._specs:
            raise ValueError(f"event type already registered: {spec.event_type}")
        self._specs[spec.event_type] = spec

    def get(self, event_type: str) -> EventSpec | None:
        return self._specs.get(event_type)

    def is_known(self, event_type: str) -> bool:
        return event_type in self._specs

    def types(self) -> list[str]:
        return sorted(self._specs)

    def by_owner(self, owner: Owner) -> list[EventSpec]:
        return [s for s in self._specs.values() if s.owner is owner]

    def upgrade_payload(
        self, event_type: str, payload: dict[str, Any], from_version: int
    ) -> dict[str, Any]:
        """Apply registered upcasters from ``from_version`` to current.

        Unknown types / no upcasters → payload returned unchanged (forward
        compatible: 新增字段不得让消费者崩溃).
        """
        spec = self.get(event_type)
        if spec is None:
            return payload
        out = dict(payload)
        for v in range(from_version, spec.schema_version):
            up = spec.upcasters.get(v)
            if up is not None:
                out = up(out, v)
        return out


# The process-wide registry. U0 seeds the representative event types from §19.2;
# later phases register their full payload schemas here as they land.
REGISTRY = EventRegistry()


def _seed_registry() -> None:
    seeds: list[EventSpec] = [
        EventSpec(
            event_type="conversation.message_created",
            owner=Owner.TURN_MANAGER,
            schema_version=1,
            payload_schema={"message_id": "str", "conv_id": "str", "sender_id": "str"},
            sensitivity=Sensitivity.SENSITIVE,
            ordering_key="conv_id",
            allowed_consumers=("ProjectionService", "MediationService", "UI"),
            ui_projection="data-message",
        ),
        EventSpec(
            event_type="conversation.turn_started",
            owner=Owner.TURN_MANAGER,
            schema_version=1,
            payload_schema={"turn_id": "str", "conv_id": "str"},
            ordering_key="conv_id",
            allowed_consumers=("RuntimeCoordinator", "ProjectionService"),
        ),
        EventSpec(
            event_type="governance.policy_evaluated",
            owner=Owner.GOVERNANCE,
            schema_version=1,
            payload_schema={
                "evaluation_id": "str",
                "principal_id": "str",
                "decision": "str",
            },
            sensitivity=Sensitivity.INTERNAL,
            retention=Retention.AUDIT,
            allowed_consumers=("ProjectionService", "RuntimeCoordinator", "ReleaseGate"),
        ),
        EventSpec(
            event_type="governance.deletion_epoch_advanced",
            owner=Owner.GOVERNANCE,
            schema_version=1,
            payload_schema={"scope": "str", "epoch": "int"},
            retention=Retention.AUDIT,
            ordering_key="scope",
            allowed_consumers=("RuntimeCoordinator", "MediationService", "ReleaseGate"),
        ),
        EventSpec(
            event_type="governance.deletion_requested",
            owner=Owner.GOVERNANCE,
            schema_version=1,
            payload_schema={
                "deletion_id": "str",
                "conv_id": "str",
                "epoch_before": "str",
                "epoch_after": "str",
            },
            retention=Retention.AUDIT,
            ordering_key="conv_id",
            allowed_consumers=("ProjectionService", "RuntimeCoordinator", "ReleaseGate"),
        ),
        EventSpec(
            event_type="governance.deletion_completed",
            owner=Owner.GOVERNANCE,
            schema_version=1,
            payload_schema={
                "deletion_id": "str",
                "conv_id": "str",
                "status": "str",
                "probes_passed": "int",
            },
            retention=Retention.AUDIT,
            ordering_key="conv_id",
            allowed_consumers=("ProjectionService", "RuntimeCoordinator", "UI"),
        ),
        EventSpec(
            event_type="projection.memory_created",
            owner=Owner.PROJECTION,
            schema_version=1,
            payload_schema={"claim_id": "str", "conv_id": "str"},
            sensitivity=Sensitivity.SENSITIVE,
            allowed_consumers=("UI", "MediationService"),
        ),
        EventSpec(
            event_type="projection.trace_invalidated",
            owner=Owner.PROJECTION,
            schema_version=1,
            payload_schema={"trace_id": "str", "reason": "str"},
            allowed_consumers=("MediationService", "UI"),
        ),
        EventSpec(
            event_type="runtime.run_started",
            owner=Owner.RUNTIME,
            schema_version=1,
            payload_schema={"run_id": "str", "root_run_id": "str", "conv_id": "str"},
            ordering_key="run_id",
            allowed_consumers=("MediationService", "ProjectionService", "UI"),
            ui_projection="data-run",
        ),
        EventSpec(
            event_type="runtime.wait_entered",
            owner=Owner.RUNTIME,
            schema_version=1,
            payload_schema={"wait_id": "str", "run_id": "str", "wait_type": "str"},
            ordering_key="run_id",
            allowed_consumers=("MediationService", "UI"),
            ui_projection="data-wait",
        ),
        EventSpec(
            event_type="runtime.effect_unknown",
            owner=Owner.RUNTIME,
            schema_version=1,
            payload_schema={"effect_id": "str", "run_id": "str", "risk": "str"},
            retention=Retention.AUDIT,
            ordering_key="run_id",
            allowed_consumers=("MediationService", "UI"),
        ),
        # ── U2 minimal Runtime Ledger lifecycle (§11, §22.1, §30 U2) ──
        EventSpec(
            event_type="runtime.run_created",
            owner=Owner.RUNTIME,
            schema_version=1,
            payload_schema={
                "run_id": "str",
                "root_run_id": "str",
                "conv_id": "str",
                "root_turn_id": "str",
                "trigger_message_id": "str",
            },
            ordering_key="run_id",
            allowed_consumers=("MediationService", "ProjectionService", "UI"),
            ui_projection="data-run",
        ),
        EventSpec(
            event_type="runtime.branch_created",
            owner=Owner.RUNTIME,
            schema_version=1,
            payload_schema={
                "branch_id": "str",
                "run_id": "str",
                "agent_id": "str",
                "task_id": "str",
                "parent_branch_id": "str",
            },
            ordering_key="run_id",
            allowed_consumers=("MediationService", "ProjectionService", "UI"),
            ui_projection="data-run",
        ),
        EventSpec(
            event_type="runtime.attempt_started",
            owner=Owner.RUNTIME,
            schema_version=1,
            payload_schema={
                "attempt_id": "str",
                "branch_id": "str",
                "run_id": "str",
                "turn_id": "str",
                "attempt_no": "int",
            },
            ordering_key="run_id",
            allowed_consumers=("MediationService", "ProjectionService", "UI"),
        ),
        EventSpec(
            event_type="runtime.attempt_finished",
            owner=Owner.RUNTIME,
            schema_version=1,
            payload_schema={
                "attempt_id": "str",
                "branch_id": "str",
                "run_id": "str",
                "turn_id": "str",
                "status": "str",
            },
            ordering_key="run_id",
            allowed_consumers=("MediationService", "ProjectionService", "UI"),
        ),
        EventSpec(
            event_type="runtime.envelope_committed",
            owner=Owner.RUNTIME,
            schema_version=1,
            payload_schema={
                "envelope_id": "str",
                "branch_id": "str",
                "run_id": "str",
                "seq": "int",
                "envelope_hash": "str",
            },
            ordering_key="branch_id",
            allowed_consumers=("ProjectionService", "RuntimeCoordinator"),
        ),
        # LingFrame P0-3: declarative state-machine transition fact. The durable
        # audit trail of "how a Run/Branch/Attempt status was reached" — including
        # ILLEGAL/CONFLICT writes the table physically suppressed (e.g. a recovery
        # success that must not overwrite a cancel intent). Observe-only; never gates.
        EventSpec(
            event_type="runtime.state_transition",
            owner=Owner.RUNTIME,
            schema_version=1,
            payload_schema={
                "aggregate_type": "str",
                "aggregate_id": "str",
                "from_status": "str",
                "to_status": "str",
                "outcome": "str",
                "reason": "str",
                "version": "int",
            },
            sensitivity=Sensitivity.INTERNAL,
            retention=Retention.AUDIT,
            ordering_key="aggregate_id",
            allowed_consumers=("RuntimeCoordinator", "ProjectionService", "UI"),
        ),
        # LingFrame P1-1: provable resource retirement. The terminal fact is
        # DELAYED until the resource manifest is all-RECLAIMED (subprocess exit
        # code observed / task done / handle closed / weakref collected / path
        # absent) — never emitted just because close() returned. Observe-only.
        EventSpec(
            event_type="runtime.resource_retired",
            owner=Owner.RUNTIME,
            schema_version=1,
            payload_schema={
                "resource_id": "str",
                "retired": "bool",
                "drain_ok": "bool",
                "forced": "bool",
                "reason": "str",
                "checks": "list",
            },
            sensitivity=Sensitivity.INTERNAL,
            retention=Retention.AUDIT,
            ordering_key="aggregate_id",
            allowed_consumers=("RuntimeCoordinator", "ProjectionService", "UI"),
        ),
        # LingFrame P1-1: the LeakDetectionEvent analog. Emitted INSTEAD of the
        # retired fact when reclamation is not proven; carries the diagnostic
        # checklist + type-level reference chain + optional tracemalloc summary.
        EventSpec(
            event_type="runtime.resource_leak_detected",
            owner=Owner.RUNTIME,
            schema_version=1,
            payload_schema={
                "resource_id": "str",
                "retired": "bool",
                "reason": "str",
                "leaks": "list",
                "unknowns": "list",
                "referrers": "dict",
                "tracemalloc": "dict",
            },
            sensitivity=Sensitivity.INTERNAL,
            retention=Retention.AUDIT,
            ordering_key="aggregate_id",
            allowed_consumers=("RuntimeCoordinator", "ProjectionService", "UI"),
        ),
        # ── U3 Wait / Checkpoint / Lease / Effect / Recovery (§12-14, §30 U3) ──
        EventSpec(
            event_type="runtime.wait_created",
            owner=Owner.RUNTIME,
            schema_version=1,
            payload_schema={
                "wait_id": "str",
                "run_id": "str",
                "wait_kind": "str",
                "source_object_id": "str",
            },
            ordering_key="run_id",
            allowed_consumers=("MediationService", "ProjectionService", "UI"),
            ui_projection="data-wait",
        ),
        EventSpec(
            event_type="runtime.wait_resolved",
            owner=Owner.RUNTIME,
            schema_version=1,
            payload_schema={
                "wait_id": "str",
                "run_id": "str",
                "status": "str",
                "resume_strategy": "str",
            },
            ordering_key="run_id",
            allowed_consumers=("MediationService", "ProjectionService", "UI"),
            ui_projection="data-wait",
        ),
        EventSpec(
            event_type="runtime.lease_acquired",
            owner=Owner.RUNTIME,
            schema_version=1,
            payload_schema={
                "run_id": "str",
                "worker_id": "str",
                "epoch": "int",
                "fencing_token": "str",
            },
            retention=Retention.AUDIT,
            ordering_key="run_id",
            allowed_consumers=("RuntimeCoordinator", "ProjectionService"),
        ),
        EventSpec(
            event_type="runtime.lease_renewed",
            owner=Owner.RUNTIME,
            schema_version=1,
            payload_schema={"run_id": "str", "epoch": "int"},
            ordering_key="run_id",
            allowed_consumers=("RuntimeCoordinator",),
        ),
        EventSpec(
            event_type="runtime.lease_released",
            owner=Owner.RUNTIME,
            schema_version=1,
            payload_schema={"run_id": "str", "epoch": "int"},
            ordering_key="run_id",
            allowed_consumers=("RuntimeCoordinator", "ProjectionService"),
        ),
        EventSpec(
            event_type="runtime.checkpoint_prepared",
            owner=Owner.RUNTIME,
            schema_version=1,
            payload_schema={
                "checkpoint_id": "str",
                "run_id": "str",
                "manifest_hash": "str",
            },
            ordering_key="run_id",
            allowed_consumers=("RuntimeCoordinator", "ProjectionService"),
        ),
        EventSpec(
            event_type="runtime.checkpoint_committed",
            owner=Owner.RUNTIME,
            schema_version=1,
            payload_schema={
                "checkpoint_id": "str",
                "run_id": "str",
                "envelope_id": "str",
            },
            ordering_key="run_id",
            allowed_consumers=("RuntimeCoordinator", "ProjectionService", "UI"),
            ui_projection="data-run",
        ),
        EventSpec(
            event_type="runtime.checkpoint_invalidated",
            owner=Owner.RUNTIME,
            schema_version=1,
            payload_schema={"checkpoint_id": "str", "run_id": "str", "reason": "str"},
            retention=Retention.AUDIT,
            ordering_key="run_id",
            allowed_consumers=("RuntimeCoordinator", "UI"),
        ),
        EventSpec(
            event_type="runtime.effect_prepared",
            owner=Owner.RUNTIME,
            schema_version=1,
            payload_schema={
                "effect_id": "str",
                "run_id": "str",
                "effect_kind": "str",
                "idempotency_key": "str",
            },
            ordering_key="run_id",
            allowed_consumers=("RuntimeCoordinator", "ProjectionService"),
        ),
        EventSpec(
            event_type="runtime.effect_dispatched",
            owner=Owner.RUNTIME,
            schema_version=1,
            payload_schema={
                "effect_id": "str",
                "run_id": "str",
                "provider_operation_id": "str",
            },
            ordering_key="run_id",
            allowed_consumers=("RuntimeCoordinator", "ProjectionService"),
        ),
        EventSpec(
            event_type="runtime.effect_completed",
            owner=Owner.RUNTIME,
            schema_version=1,
            payload_schema={"effect_id": "str", "run_id": "str", "response_hash": "str"},
            ordering_key="run_id",
            allowed_consumers=("RuntimeCoordinator", "ProjectionService", "UI"),
        ),
        EventSpec(
            event_type="runtime.effect_failed",
            owner=Owner.RUNTIME,
            schema_version=1,
            payload_schema={
                "effect_id": "str",
                "run_id": "str",
                "error_code": "str",
                "risk_level": "str",
            },
            retention=Retention.AUDIT,
            ordering_key="run_id",
            allowed_consumers=("RuntimeCoordinator", "ProjectionService", "UI"),
        ),
        EventSpec(
            event_type="runtime.effect_reconciled",
            owner=Owner.RUNTIME,
            schema_version=1,
            payload_schema={"effect_id": "str", "run_id": "str", "status": "str"},
            retention=Retention.AUDIT,
            ordering_key="run_id",
            allowed_consumers=("RuntimeCoordinator", "ProjectionService"),
        ),
        EventSpec(
            event_type="runtime.run_recovering",
            owner=Owner.RUNTIME,
            schema_version=1,
            payload_schema={"run_id": "str", "reason": "str"},
            ordering_key="run_id",
            allowed_consumers=("MediationService", "ProjectionService", "UI"),
            ui_projection="data-run",
        ),
        EventSpec(
            event_type="runtime.run_recovered",
            owner=Owner.RUNTIME,
            schema_version=1,
            payload_schema={
                "run_id": "str",
                "checkpoint_id": "str",
                "new_epoch": "int",
            },
            ordering_key="run_id",
            allowed_consumers=("MediationService", "ProjectionService", "UI"),
            ui_projection="data-run",
        ),
        EventSpec(
            event_type="runtime.run_unrecoverable",
            owner=Owner.RUNTIME,
            schema_version=1,
            payload_schema={"run_id": "str", "reason": "str"},
            retention=Retention.AUDIT,
            ordering_key="run_id",
            allowed_consumers=("MediationService", "ProjectionService", "UI"),
            ui_projection="data-run",
        ),
        EventSpec(
            event_type="runtime.run_resume_requested",
            owner=Owner.RUNTIME,
            schema_version=1,
            payload_schema={
                "run_id": "str",
                "turn_id": "str",
                "agent_id": "str",
                "checkpoint_id": "str",
                "new_epoch": "int",
            },
            ordering_key="run_id",
            allowed_consumers=("RuntimeCoordinator", "ProjectionService", "UI"),
            ui_projection="data-run",
        ),
        EventSpec(
            event_type="workspace.snapshot_created",
            owner=Owner.ARTIFACT_WORKSPACE,
            schema_version=1,
            payload_schema={"snapshot_id": "str", "workspace_id": "str"},
            ordering_key="workspace_id",
            allowed_consumers=("RuntimeCoordinator", "UI"),
        ),
        EventSpec(
            event_type="workspace.git_commit_recorded",
            owner=Owner.ARTIFACT_WORKSPACE,
            schema_version=1,
            payload_schema={"commit_sha": "str", "workspace_id": "str", "conv_id": "str"},
            ordering_key="workspace_id",
            allowed_consumers=("ProjectionService", "MediationService", "UI"),
        ),
        EventSpec(
            event_type="mediation.checkpoint_presented",
            owner=Owner.MEDIATION,
            schema_version=1,
            payload_schema={"checkpoint_id": "str", "run_id": "str"},
            ordering_key="run_id",
            allowed_consumers=("UI",),
            ui_projection="data-interaction-checkpoint",
        ),
        EventSpec(
            event_type="mediation.intervention_queued",
            owner=Owner.MEDIATION,
            schema_version=1,
            payload_schema={"intervention_id": "str", "run_id": "str", "branch_id": "str"},
            ordering_key="run_id",
            allowed_consumers=("RuntimeCoordinator", "UI"),
        ),
        # ── U7 Intervention & Pre-effect Gate (§16, §30 U7) ──
        EventSpec(
            event_type="mediation.intervention_authorized",
            owner=Owner.MEDIATION,
            schema_version=1,
            payload_schema={
                "intervention_id": "str",
                "response_id": "str",
                "run_id": "str",
                "branch_id": "str",
            },
            ordering_key="run_id",
            allowed_consumers=("RuntimeCoordinator", "UI", "Benchmark"),
        ),
        EventSpec(
            event_type="mediation.intervention_injected",
            owner=Owner.MEDIATION,
            schema_version=1,
            payload_schema={
                "intervention_id": "str",
                "run_id": "str",
                "branch_id": "str",
                "turn_id": "str",
                "envelope_id": "str",
            },
            ordering_key="run_id",
            allowed_consumers=("RuntimeCoordinator", "UI", "Benchmark"),
            ui_projection="data-interaction-checkpoint",
        ),
        EventSpec(
            event_type="mediation.intervention_acknowledged",
            owner=Owner.MEDIATION,
            schema_version=1,
            payload_schema={"intervention_id": "str", "run_id": "str", "turn_id": "str"},
            ordering_key="run_id",
            allowed_consumers=("UI", "Benchmark"),
            ui_projection="data-interaction-checkpoint",
        ),
        EventSpec(
            event_type="mediation.intervention_expired",
            owner=Owner.MEDIATION,
            schema_version=1,
            payload_schema={"intervention_id": "str", "run_id": "str", "reason": "str"},
            ordering_key="run_id",
            allowed_consumers=("UI", "Benchmark"),
        ),
        EventSpec(
            event_type="mediation.intervention_canceled",
            owner=Owner.MEDIATION,
            schema_version=1,
            payload_schema={"intervention_id": "str", "run_id": "str"},
            ordering_key="run_id",
            allowed_consumers=("UI", "Benchmark"),
        ),
        EventSpec(
            event_type="mediation.intervention_failed",
            owner=Owner.MEDIATION,
            schema_version=1,
            payload_schema={"intervention_id": "str", "run_id": "str", "reason": "str"},
            ordering_key="run_id",
            allowed_consumers=("UI", "Benchmark"),
        ),
        # ── U4 Jarvis Observe Shadow (§15, §30 U4) ──
        EventSpec(
            event_type="mediation.session_opened",
            owner=Owner.MEDIATION,
            schema_version=1,
            payload_schema={
                "session_id": "str",
                "conv_id": "str",
                "root_run_lineage_id": "str",
                "mode": "str",
            },
            ordering_key="session_id",
            allowed_consumers=("ProjectionService", "UI"),
        ),
        EventSpec(
            event_type="mediation.session_closed",
            owner=Owner.MEDIATION,
            schema_version=1,
            payload_schema={"session_id": "str", "reason": "str"},
            ordering_key="session_id",
            allowed_consumers=("ProjectionService", "UI"),
        ),
        EventSpec(
            event_type="mediation.trace_projected",
            owner=Owner.MEDIATION,
            schema_version=1,
            payload_schema={
                "projection_id": "str",
                "run_id": "str",
                "through_runtime_seq": "int",
                "projection_level": "str",
            },
            ordering_key="run_id",
            allowed_consumers=("MediationService", "UI", "Benchmark"),
        ),
        EventSpec(
            event_type="mediation.evidence_frozen",
            owner=Owner.MEDIATION,
            schema_version=1,
            payload_schema={"bundle_id": "str", "run_id": "str", "trace_cursor": "int"},
            ordering_key="run_id",
            allowed_consumers=("MediationService", "Benchmark"),
        ),
        EventSpec(
            event_type="mediation.utterance_recorded",
            owner=Owner.MEDIATION,
            schema_version=1,
            payload_schema={
                "utterance_id": "str",
                "session_id": "str",
                "run_id": "str",
                "kind": "str",
                "release_action": "str",
            },
            ordering_key="session_id",
            allowed_consumers=("MediationService", "Benchmark"),
        ),
        EventSpec(
            event_type="mediation.checkpoint_detected",
            owner=Owner.MEDIATION,
            schema_version=1,
            payload_schema={
                "checkpoint_id": "str",
                "run_id": "str",
                "trigger_kind": "str",
                "severity": "str",
                "status": "str",
            },
            ordering_key="run_id",
            allowed_consumers=("MediationService", "Benchmark"),
        ),
        # CogitoAgent P0-3: read-only cost-deviation shadow signal (never gates).
        EventSpec(
            event_type="mediation.cost_signal_observed",
            owner=Owner.MEDIATION,
            schema_version=1,
            payload_schema={
                "conv_id": "str",
                "day": "str",
                "current_cost_usd": "float",
                "baseline_median_usd": "float",
                "ratio": "float",
                "threshold": "float",
                "sample_size": "int",
            },
            sensitivity=Sensitivity.INTERNAL,
            ordering_key="conv_id",
            allowed_consumers=("MediationService", "UI", "Benchmark"),
        ),
        # CogitoAgent P0-2: findings-review panel consensus (structured tally).
        # A multi-agent consensus SIGNAL, never a correctness proof; never gates.
        # Minority opinions + abstentions + missing voters are archived verbatim.
        EventSpec(
            event_type="runtime.vote_tallied",
            owner=Owner.RUNTIME,
            schema_version=1,
            payload_schema={
                "conv_id": "str",
                "vote_id": "str",
                "question": "str",
                "panel_size": "int",
                "valid_count": "int",
                "counts": "dict",
                "majority": "str",
                "decided": "bool",
                "tie": "bool",
                "consensus_label": "str",
            },
            sensitivity=Sensitivity.INTERNAL,
            ordering_key="conv_id",
            allowed_consumers=("RuntimeCoordinator", "UI", "Benchmark"),
        ),
        # ErgalicsStudio P0-3: unified science-output presentation fact. A
        # normalized per-source numeric conclusion that REUSES existing metric ids
        # (never a new contract); severity/hint carry the provenance caliber so an
        # uncalibrated proxy is never archived as a judged score. Presentation /
        # audit only - never gates a run. Idempotent by the output's canonical hash.
        EventSpec(
            event_type="runtime.science_output_observed",
            owner=Owner.RUNTIME,
            schema_version=1,
            payload_schema={
                "conv_id": "str",
                "source_kind": "str",
                "source_id": "str",
                "label": "str",
                "lang": "str",
                "metrics": "list",
                "hash": "str",
            },
            sensitivity=Sensitivity.INTERNAL,
            ordering_key="conv_id",
            allowed_consumers=("RuntimeCoordinator", "UI", "Benchmark"),
        ),
        # ── U6 Jarvis Checkpoint (§15.4, §16, §17.2, §30 U6) ──
        EventSpec(
            event_type="guidance.requested",
            owner=Owner.MEDIATION,
            schema_version=1,
            payload_schema={"request_id": "str", "checkpoint_id": "str", "run_id": "str"},
            ordering_key="run_id",
            allowed_consumers=("UI", "MediationService"),
            ui_projection="data-interaction-checkpoint",
        ),
        EventSpec(
            event_type="guidance.responded",
            owner=Owner.MEDIATION,
            schema_version=1,
            payload_schema={
                "response_id": "str",
                "request_id": "str",
                "checkpoint_id": "str",
                "run_id": "str",
                "status": "str",
            },
            ordering_key="run_id",
            allowed_consumers=("UI", "MediationService", "RuntimeCoordinator"),
            ui_projection="data-interaction-checkpoint",
        ),
        EventSpec(
            event_type="mediation.checkpoint_resolved",
            owner=Owner.MEDIATION,
            schema_version=1,
            payload_schema={
                "checkpoint_id": "str",
                "run_id": "str",
                "status": "str",
                "reason": "str",
            },
            ordering_key="run_id",
            allowed_consumers=("UI", "MediationService"),
            ui_projection="data-interaction-checkpoint",
        ),
        EventSpec(
            event_type="mediation.session_paused",
            owner=Owner.MEDIATION,
            schema_version=1,
            payload_schema={"session_id": "str", "reason": "str"},
            ordering_key="session_id",
            allowed_consumers=("ProjectionService", "UI"),
        ),
        EventSpec(
            event_type="mediation.session_resumed",
            owner=Owner.MEDIATION,
            schema_version=1,
            payload_schema={"session_id": "str"},
            ordering_key="session_id",
            allowed_consumers=("ProjectionService", "UI"),
        ),
        EventSpec(
            event_type="mediation.session_muted",
            owner=Owner.MEDIATION,
            schema_version=1,
            payload_schema={"session_id": "str", "muted": "bool"},
            ordering_key="session_id",
            allowed_consumers=("ProjectionService", "UI"),
        ),
        EventSpec(
            event_type="release.allowed",
            owner=Owner.RELEASE_GATE,
            schema_version=1,
            payload_schema={"decision_id": "str", "channel": "str"},
            retention=Retention.AUDIT,
            allowed_consumers=("TurnManager", "RuntimeCoordinator", "MediationService"),
        ),
        EventSpec(
            event_type="release.redacted",
            owner=Owner.RELEASE_GATE,
            schema_version=1,
            payload_schema={"decision_id": "str", "channel": "str", "field_mask": "list"},
            retention=Retention.AUDIT,
            allowed_consumers=("TurnManager", "RuntimeCoordinator", "MediationService"),
        ),
        EventSpec(
            event_type="release.denied",
            owner=Owner.RELEASE_GATE,
            schema_version=1,
            payload_schema={"decision_id": "str", "channel": "str", "reason_code": "str"},
            retention=Retention.AUDIT,
            allowed_consumers=("TurnManager", "RuntimeCoordinator", "MediationService"),
        ),
    ]
    for spec in seeds:
        REGISTRY.register(spec)


_seed_registry()