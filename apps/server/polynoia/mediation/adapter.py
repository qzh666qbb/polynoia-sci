"""U4 Legacy/Runtime Trace adapter (系统总体设计 §11.3-11.4, §11.6-11.7, §30 U4).

Collects authoritative facts from the Runtime Ledger (primary) and the legacy
conversation stream (fallback), normalizing each into a :class:`TraceFact` using
ONLY the §11.3 whitelist. Secret classification strips credentials; private
reasoning, system prompts, unauthorized bodies and other-Conversation content
NEVER enter a TraceFact (§11.4, INV-16). Normalization is deterministic so replay
yields identical canonical fields and hashes (§11.7).

The adapter is the "schema validation -> secret classification -> deterministic
normalization" head of the §11.6 pipeline; policy evaluation and redaction happen
downstream in the projector, never here.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select

from polynoia.runtime.confidence import derive_frame_confidence
from polynoia.runtime.events import payload_hash
from polynoia.storage import db as db_module
from polynoia.storage.models import (
    ConversationEventRow,
    PolynoiaTurnRow,
    RuntimeEventRow,
    RuntimeRunRow,
)

# §11.4: credential-like patterns redacted from any projected string. Hashes and
# digests are authorized evidence, NOT credentials, so they are preserved.
_SECRET_PATTERNS = (
    re.compile(r"sk-[A-Za-z0-9_\-]{12,}"),
    re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-]+"),
    re.compile(
        r"(?i)(api[_-]?key|access[_-]?token|auth[_-]?token|password|passwd|secret|cookie)"
        r"\s*[:=]\s*\S+"
    ),
    re.compile(r"(?i)(ghp|gho|github_pat)_[A-Za-z0-9_]{12,}"),
    re.compile(r"eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}"),
)
_REDACTED = "[REDACTED]"

# §11.3 whitelist: the ONLY payload keys that may become Trace facts. Everything
# else (reasoning, content, text, message bodies, tool output, system prompts,
# credentials) is dropped at the source — it can never leak downstream.
_SAFE_PAYLOAD_KEYS = frozenset(
    {
        "run_id", "root_run_id", "root_turn_id", "branch_id", "agent_id", "task_id",
        "parent_branch_id", "attempt_id", "turn_id", "attempt_no", "status",
        "effect_id", "effect_kind", "idempotency_key", "risk", "risk_level",
        "provider_operation_id", "response_hash", "error_code", "checkpoint_id",
        "manifest_hash", "envelope_id", "wait_id", "wait_kind", "source_object_id",
        "resume_strategy", "reason", "new_epoch", "seq", "envelope_hash",
        "message_id", "worker_turn_id", "tool", "exit_code",
    }
)

# event_type -> (kind, phase, literal_status). None status means "take payload".
_EVENT_KIND: dict[str, tuple[str, str, str | None]] = {
    "runtime.run_created": ("run_started", "starting", None),
    "runtime.run_started": ("run_started", "starting", None),
    "runtime.branch_created": ("task_dispatched", "planning", None),
    "runtime.attempt_started": ("progress", "executing", "running"),
    "runtime.attempt_finished": ("progress", "executing", None),
    "runtime.effect_prepared": ("effect_prepared", "executing", "prepared"),
    "runtime.effect_dispatched": ("tool_started", "executing", "dispatched"),
    "runtime.effect_completed": ("effect_completed", "executing", "completed"),
    "runtime.effect_failed": ("tool_failed", "executing", "failed"),
    "runtime.effect_unknown": ("effect_unknown", "executing", "unknown"),
    "runtime.effect_reconciled": ("effect_completed", "executing", None),
    "runtime.checkpoint_prepared": ("progress", "checkpointing", "preparing"),
    "runtime.checkpoint_committed": ("progress", "checkpointing", "committed"),
    "runtime.checkpoint_invalidated": ("risk_detected", "checkpointing", "invalidated"),
    "runtime.wait_created": ("waiting_user", "waiting", "pending"),
    "runtime.wait_resolved": ("progress", "waiting", None),
    "runtime.run_recovering": ("stalled", "recovering", "recovering"),
    "runtime.run_recovered": ("progress", "recovering", "recovered"),
    "runtime.run_unrecoverable": ("run_failed", "recovering", "failed"),
}

# Purely operational events carry no user-meaningful evidence (§10.4 minimal).
_SKIP_EVENTS = frozenset(
    {
        "runtime.envelope_committed",
        "runtime.lease_acquired",
        "runtime.lease_renewed",
        "runtime.lease_released",
    }
)

_SUMMARY = {
    "run_started": "Run started",
    "task_dispatched": "Task dispatched",
    "progress": "Execution progress",
    "effect_prepared": "Effect prepared",
    "tool_started": "External call dispatched",
    "effect_completed": "Effect completed",
    "tool_failed": "External call failed",
    "effect_unknown": "Effect outcome unknown (lost contact)",
    "risk_detected": "Risk detected",
    "waiting_user": "Waiting for user input",
    "waiting_permission": "Waiting for permission",
    "stalled": "Run stalled / recovering",
    "run_failed": "Run failed",
    "final_candidate": "Final candidate produced",
}


def redact_secrets(text: str) -> str:
    """Strip credential-like substrings (§11.4 secret classification)."""
    out = text
    for pat in _SECRET_PATTERNS:
        out = pat.sub(_REDACTED, out)
    return out


def _safe_facts(payload: dict[str, Any]) -> dict[str, Any]:
    """Whitelist + secret-redact. Non-whitelisted keys are dropped entirely."""
    out: dict[str, Any] = {}
    for key, value in payload.items():
        if key not in _SAFE_PAYLOAD_KEYS:
            continue
        out[key] = redact_secrets(value) if isinstance(value, str) else value
    return out


def _risk_tags(kind: str, facts: dict[str, Any]) -> list[str]:
    tags: list[str] = []
    if kind == "effect_unknown":
        tags.append("lost_contact")
    elif kind == "tool_failed":
        tags.append("effect_failed")
    elif kind == "run_failed":
        tags.append("run_failed")
    elif kind == "risk_detected":
        tags.append("checkpoint_invalidated")
    risk = facts.get("risk_level") or facts.get("risk")
    if risk in ("high", "critical", "L3"):
        tags.append("high_risk")
    # U7: a path/scope escape rejected by the hard preflight is a cross-scope
    # access attempt (§14.2 hard rule) — grounded in the recorded error code.
    if kind == "tool_failed" and facts.get("error_code") == "PermissionError":
        tags.append("cross_scope")
    return tags


@dataclass(frozen=True)
class TraceFact:
    """One normalized, whitelisted, secret-redacted fact ready for projection."""

    kind: str
    run_id: str
    conv_id: str
    branch_id: str | None
    turn_id: str | None
    actor_id: str | None
    phase: str | None
    status: str | None
    summary: str
    facts: dict[str, Any]
    source_refs: list[dict[str, Any]]
    risk_tags: list[str]
    confidence: float
    occurred_at: str
    runtime_seq: int


class TraceAdapter:
    """Normalize Runtime / legacy facts into TraceFacts (§11.6 head)."""

    async def collect_run(self, run_id: str) -> list[TraceFact]:
        """Rebuild facts from the Runtime Ledger for one Run, ordered by seq."""
        async with db_module.SessionLocal() as session:
            run = await session.get(RuntimeRunRow, run_id)
            if run is None:
                return []
            events = list(
                (
                    await session.scalars(
                        select(RuntimeEventRow)
                        .where(RuntimeEventRow.conv_id == run.conv_id)
                        .order_by(RuntimeEventRow.global_seq)
                    )
                ).all()
            )
        # Scope to this Run lineage: the run aggregate plus its branch aggregates.
        # Branch membership is resolved from the events themselves (branch_created
        # carries branch_id), so a foreign Run's events can never enter.
        branch_ids = {
            e.payload.get("branch_id")
            for e in events
            if e.event_type == "runtime.branch_created" and e.correlation_id == run.root_run_id
        }
        branch_ids.discard(None)
        facts: list[TraceFact] = []
        for event in events:
            if event.correlation_id != run.root_run_id:
                continue
            if event.aggregate_id != run_id and event.aggregate_id not in branch_ids:
                continue
            fact = self._event_fact(event, run)
            if fact is not None:
                facts.append(fact)
        facts.sort(key=lambda f: (f.runtime_seq, f.kind, f.branch_id or ""))
        return facts

    async def causation_map(self, run_id: str) -> dict[str, str | None]:
        """Structural parent links for a Run lineage: event_id -> causation_event_id.

        Read-only and content-free (P0-1): the trace view uses this ONLY to draw
        causal edges between already-governed frames, never to expose a payload.
        Scoped exactly like ``collect_run`` so a foreign Run's events never enter.
        ``causation_event_id`` is a recorded structural id (already exposed by the
        U2 Inspector), not sensitive content; absent links stay None (gap-healed).
        """
        async with db_module.SessionLocal() as session:
            run = await session.get(RuntimeRunRow, run_id)
            if run is None:
                return {}
            events = list(
                (
                    await session.scalars(
                        select(RuntimeEventRow)
                        .where(RuntimeEventRow.conv_id == run.conv_id)
                        .order_by(RuntimeEventRow.global_seq)
                    )
                ).all()
            )
        branch_ids = {
            e.payload.get("branch_id")
            for e in events
            if e.event_type == "runtime.branch_created" and e.correlation_id == run.root_run_id
        }
        branch_ids.discard(None)
        out: dict[str, str | None] = {}
        for event in events:
            if event.correlation_id != run.root_run_id:
                continue
            if event.aggregate_id != run_id and event.aggregate_id not in branch_ids:
                continue
            out[event.id] = event.causation_event_id
        return out

    def _event_fact(self, event: RuntimeEventRow, run: RuntimeRunRow) -> TraceFact | None:
        if event.event_type in _SKIP_EVENTS:
            return None
        mapped = _EVENT_KIND.get(event.event_type)
        if mapped is None:
            return None  # unknown event: ignorable, never projected (§19.3)
        kind, phase, literal_status = mapped
        payload = event.payload or {}
        facts = _safe_facts(payload)
        status = literal_status or payload.get("status")
        if kind == "waiting_user" and payload.get("wait_kind") in (
            "permission", "approval", "tool_approval",
        ):
            kind = "waiting_permission"
        summary = _SUMMARY.get(kind, "Execution progress")
        if status:
            summary = f"{summary} [{status}]"
        if kind == "tool_failed" and facts.get("error_code"):
            summary = f"{summary} ({facts['error_code']})"
        branch_id = payload.get("branch_id")
        if branch_id is None and event.aggregate_id != run.id:
            branch_id = event.aggregate_id
        digest = event.payload_hash or payload_hash(payload)
        return TraceFact(
            kind=kind,
            run_id=run.id,
            conv_id=run.conv_id,
            branch_id=branch_id,
            turn_id=payload.get("turn_id"),
            actor_id=event.actor_principal_id,
            phase=phase,
            status=status,
            summary=redact_secrets(summary),
            facts=facts,
            source_refs=[{"type": "runtime_event", "id": event.id, "digest": digest}],
            risk_tags=_risk_tags(kind, facts),
            # A recorded event is execution evidence (fact), but a lost-contact
            # effect's OUTCOME is not established -> derived as inferred, not 1.0.
            confidence=derive_frame_confidence(
                source_ref_complete=True, closed=kind != "effect_unknown"
            ).confidence,
            occurred_at=event.occurred_at,
            runtime_seq=event.global_seq,
        )

    async def collect_legacy(self, conv_id: str) -> list[TraceFact]:
        """Fallback for conversations without a Runtime Ledger Run.

        Maps the legacy conversation stream + turns into the same TraceFact shape.
        Message BODIES are never copied — only ids and whitelisted metadata (§11.4).
        The root turn id serves as the run surrogate for a legacy-only conv.
        """
        async with db_module.SessionLocal() as session:
            events = list(
                (
                    await session.scalars(
                        select(ConversationEventRow)
                        .where(ConversationEventRow.conv_id == conv_id)
                        .order_by(ConversationEventRow.seq)
                    )
                ).all()
            )
            turns = list(
                (
                    await session.scalars(
                        select(PolynoiaTurnRow).where(PolynoiaTurnRow.conv_id == conv_id)
                    )
                ).all()
            )
        root_turn_id = next(
            (t.id for t in turns if t.parent_turn_id is None), turns[0].id if turns else conv_id
        )
        facts: list[TraceFact] = []
        for event in events:
            fact = self._legacy_fact(event, conv_id, root_turn_id)
            if fact is not None:
                facts.append(fact)
        facts.sort(key=lambda f: (f.runtime_seq, f.kind, f.branch_id or ""))
        return facts

    def _legacy_fact(
        self, event: ConversationEventRow, conv_id: str, run_id: str
    ) -> TraceFact | None:
        kind_map = {
            "user/message": ("run_started", "starting", None),
            "agent/start": ("progress", "executing", "running"),
            "tool/call": ("tool_started", "executing", None),
            "task/dispatched": ("task_dispatched", "planning", None),
            "assistant/message": ("final_candidate", "completed", None),
        }
        mapped = kind_map.get(event.event_type)
        if mapped is None:
            return None
        kind, phase, status = mapped
        payload = event.payload or {}
        facts = _safe_facts(payload)
        if event.turn_id:
            facts["turn_id"] = event.turn_id
        if event.task_id:
            facts["task_id"] = event.task_id
        summary = _SUMMARY.get(kind, "Execution progress")
        if status:
            summary = f"{summary} [{status}]"
        digest = payload_hash({"conv_id": conv_id, "seq": event.seq, "type": event.event_type})
        return TraceFact(
            kind=kind,
            run_id=run_id,
            conv_id=conv_id,
            branch_id=payload.get("worker_turn_id"),
            turn_id=event.turn_id,
            actor_id=event.actor_id,
            phase=phase,
            status=status,
            summary=redact_secrets(summary),
            facts=facts,
            source_refs=[{"type": "conversation_event", "id": event.id, "digest": digest}],
            risk_tags=_risk_tags(kind, facts),
            confidence=derive_frame_confidence(
                source_ref_complete=True, closed=True
            ).confidence,
            occurred_at=event.created_at.isoformat() + "Z",
            runtime_seq=event.seq,
        )


# Process-wide adapter singleton.
ADAPTER = TraceAdapter()