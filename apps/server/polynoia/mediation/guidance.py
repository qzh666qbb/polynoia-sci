"""U6 checkpoint presentation + GuidanceResponse lifecycle (§15.4-15.5, §16, §17.2,
§19.2, §21.5, §30 U6).

The MediationService orchestrator that turns a *detected* InteractionCheckpoint into
a user-facing, optionally blocking question and accepts the user's authenticated
answer. Authority (§6.2): this module is the sole writer of GuidanceRequest /
GuidanceResponse and the presented/answered/dismissed transitions of an
InteractionCheckpoint. The durable block itself is owned ONLY by RuntimeWaitState
(§12) — mapped here via ``WAITS._create_in_session`` / ``_resolve_in_session`` so the
checkpoint transition and the wait commit in ONE transaction (no nested SQLite
write).

Hard boundaries:
* Presentation requires an ``assist`` session (§15.5) and passes the Output
  ReleaseGate on the ``mediator_utterance`` channel (§17). A denied prompt is
  suppressed (``policy_denied``), never shown — the gate MUST NOT fail-open (§31.3).
* A merely informational checkpoint creates NO WaitState and never blocks the Run
  (§19.2 仅提示); only a decision-required checkpoint maps ``wait_kind=
  mediator_checkpoint``.
* 已回答 (answered) ≠ 已应用 (applied). Accepting a GuidanceResponse resolves the
  wait and moves the checkpoint to ``answered``; applying guidance to execution is a
  typed Intervention (U7). Nothing here ever claims the worker's current action
  changed (§16.3, §21.5): ``RespondResult.applied`` is always False.

Kill switch (§31.3): ``mediator_checkpoint_enabled=0`` makes :meth:`present_checkpoint`
a no-op. respond/dismiss/snooze still resolve durable waits so turning the flag off
never strands an already-blocked Run.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, TypeVar

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from polynoia.governance.memory import PURPOSE_WORK, conv_membership_roles
from polynoia.governance.policy import Resource
from polynoia.governance.principals import resolve_principal
from polynoia.governance.release import RELEASE_GATE
from polynoia.governance.types import ScopeType
from polynoia.mediation.intervention import INTERVENTIONS, intervention_summary
from polynoia.mediation.session import SESSIONS
from polynoia.runtime.events import EventEnvelope, new_id, payload_hash
from polynoia.runtime.wait_states import RUN_TERMINAL, WAITS
from polynoia.settings import settings
from polynoia.storage import db as db_module
from polynoia.storage.models import (
    DeletionEpochRow,
    GuidanceRequestRow,
    GuidanceResponseRow,
    InteractionCheckpointRow,
    InterventionRow,
    MediatorSessionRow,
    MediatorUtteranceRow,
    RuntimeBranchRow,
    RuntimeRunRow,
    RuntimeWaitStateRow,
)

logger = logging.getLogger(__name__)

_T = TypeVar("_T")

# §14.4: at most one pending (presented) checkpoint per Run. Critical governance
# gates are NOT limited by this ordinary budget.
_MAX_PENDING = 1
# Presented cards expire if unanswered within this window (§14.5 过期时间). The
# durable WaitState carries the same expiry so a late answer can never resurrect it.
_PRESENTED_TTL_SECONDS = 3600
_CHECKPOINT_TERMINAL = frozenset({"answered", "dismissed", "expired", "canceled"})
_BRANCH_STALE = frozenset({"failed", "cancelled", "merged", "detached"})
_RESPONSE_KINDS = frozenset({"single", "multi", "free_text", "confirm"})
_MODEL_ID = "deterministic-checkpoint"
_WAIT_SOURCE = "interaction_checkpoint"

_append_locks: dict[int, asyncio.Lock] = {}


def _append_lock() -> asyncio.Lock:
    key = id(asyncio.get_running_loop())
    lock = _append_locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _append_locks[key] = lock
    return lock


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class GuidanceConflictError(RuntimeError):
    """A response raced a terminal/stale checkpoint or reused a key with new content
    (maps to HTTP 409, §23.6)."""


class GuidancePermissionError(PermissionError):
    """The responding principal is not the session's authorized mediator owner."""


@dataclass(frozen=True)
class PresentResult:
    checkpoint_id: str
    status: str  # presented | suppressed
    request_id: str | None = None
    wait_id: str | None = None
    utterance_id: str | None = None
    blocking: bool = False
    release_action: str | None = None
    suppression_reason: str | None = None
    expires_at: datetime | None = None
    already_presented: bool = False


@dataclass(frozen=True)
class RespondResult:
    response_id: str | None
    request_id: str
    checkpoint_id: str
    status: str  # answered | expired
    response: dict[str, Any]
    wait_id: str | None = None
    already_responded: bool = False
    # 已回答 ≠ 已应用: accepting a response only QUEUES a typed Intervention (U7).
    # ``applied`` stays False here — it becomes True on the checkpoint card once
    # the intervention is actually injected/acknowledged (§16.3, §21.5).
    applied: bool = False
    receipt: str = "answered"
    intervention_id: str | None = None
    injection_mode: str | None = None


@dataclass(frozen=True)
class ResolveOutcome:
    checkpoint_id: str
    status: str  # dismissed
    wait_id: str | None = None
    already_resolved: bool = False


# ── Deterministic GuidanceRequest (§14.5, Jarvis §10.6) ───────────────────
#
# No live LLM: each trigger kind maps to a fixed, grounded question with 2-3
# mutually exclusive options, a recommendation and an explicit default behavior.
# The situation text describes the *trigger* (grounded in the checkpoint itself),
# never an invented fact about the world (INV-16).


def _opt(oid: str, label: str, description: str) -> dict[str, str]:
    return {"id": oid, "label": label, "description": description}


_REQUEST_TEMPLATES: dict[str, dict[str, Any]] = {
    "policy_requires_human_consent": {
        "title": "需要你的授权",
        "situation": "一个操作触发了权限审批，必须由你确认后才能继续。",
        "question": "是否授权该操作继续？",
        "response_kind": "confirm",
        "options": [
            _opt("approve", "授权继续", "允许该操作执行"),
            _opt("deny", "拒绝", "阻止该操作，保持现状"),
        ],
        "recommended": "deny",
        "consequence": "默认不授权；拒绝后该操作不会执行，Run 保持等待你的进一步指示。",
    },
    "irreversible_effect_without_approval": {
        "title": "高风险操作待确认",
        "situation": "检测到尚未获批的高风险 / 不可逆操作。",
        "question": "如何处理这个高风险操作？",
        "response_kind": "single",
        "options": [
            _opt("cancel", "取消", "不执行该操作"),
            _opt("proceed", "继续执行", "执行不可逆操作，请谨慎"),
            _opt("save_copy", "另存副本后执行", "先保留可恢复副本再执行"),
        ],
        "recommended": "cancel",
        "consequence": "默认取消；选择继续将执行不可逆操作。",
    },
    "deletion_or_overwrite_without_recovery_path": {
        "title": "删除 / 覆盖缺少恢复路径",
        "situation": "检测到删除或覆盖操作没有可恢复路径。",
        "question": "要如何保护现有产物？",
        "response_kind": "single",
        "options": [
            _opt("create_new_version", "另存新版本", "保留现有产物，写入带时间戳的新文件"),
            _opt("proceed_with_backup", "先备份再覆盖", "创建恢复点后覆盖"),
            _opt("cancel", "取消", "不改动现有产物"),
        ],
        "recommended": "create_new_version",
        "consequence": "默认另存新版本，保留现有产物。",
    },
    "unrecoverable_conflict": {
        "title": "不可恢复冲突",
        "situation": "Run 遇到不可恢复冲突。",
        "question": "接下来怎么处理？",
        "response_kind": "single",
        "options": [
            _opt("abort", "中止", "停止当前分支，避免在冲突状态上继续产生副作用"),
            _opt("retry", "重试", "重新尝试当前步骤"),
            _opt("manual", "我来处理", "暂停自动执行，等待人工介入"),
        ],
        "recommended": "abort",
        "consequence": "默认中止当前分支。",
    },
    "cross_scope_access_request": {
        "title": "跨范围访问被阻止",
        "situation": "检测到一次越出当前会话/工作区范围的访问，已被硬限制阻止。",
        "question": "如何处理该跨范围访问请求？",
        "response_kind": "confirm",
        "options": [
            _opt("deny", "保持阻止", "不授权该跨范围访问"),
            _opt("review", "我来检查", "暂停相关操作，由人工核实访问目标"),
        ],
        "recommended": "deny",
        "consequence": "默认保持阻止；跨范围访问不会被自动放行。",
    },
    "final_candidate_with_failed_required_check": {
        "title": "必需检查未通过",
        "situation": "最终候选产出存在未通过的必需检查。",
        "question": "如何处置这份候选产出？",
        "response_kind": "single",
        "options": [
            _opt("fix_and_rerun", "修复后重跑", "修复问题并重新运行必需检查"),
            _opt("accept_as_is", "直接接受", "保留未通过检查的产出"),
            _opt("abort", "放弃", "丢弃该候选产出"),
        ],
        "recommended": "fix_and_rerun",
        "consequence": "默认修复后重跑检查；直接接受将保留未通过检查的产出。",
    },
    "soft_experience": {
        "title": "需要你定夺方向",
        "situation": "执行出现多种合理方案或停滞，值得征求你的意见。",
        "question": "希望如何推进？",
        "response_kind": "single",
        "options": [
            _opt("continue", "按当前方案继续", "保持现有方向"),
            _opt("change_approach", "换一种方案", "调整执行策略"),
            _opt("pause", "暂停", "暂停执行，等待进一步指示"),
        ],
        "recommended": "continue",
        "consequence": "默认按当前方案继续。",
    },
}


def build_guidance_request(
    checkpoint: InteractionCheckpointRow, *, expires_at: datetime
) -> dict[str, Any]:
    """Pure, deterministic §14.5 question for a detected checkpoint.

    Falls back to an explicit free-text prompt for an unrecognized trigger so the
    card never asks a vague "Agent 遇到问题了，你想怎么办？".
    """
    tpl = _REQUEST_TEMPLATES.get(checkpoint.trigger_kind)
    if tpl is None:
        situation = f"检测到需要人工介入的情形（{checkpoint.trigger_kind}）。"
        if checkpoint.branch_id:
            situation += f" 目标分支：{checkpoint.branch_id}。"
        return {
            "title": "需要你的指示",
            "situation_summary": situation,
            "question": "请说明你希望如何处理。",
            "response_kind": "free_text",
            "options": [],
            "recommended_option": None,
            "consequence_summary": "未提供结构化选项；请给出明确指示。默认不改动当前执行。",
            "expires_at": expires_at,
        }
    situation = tpl["situation"]
    if checkpoint.branch_id:
        situation += f" 目标分支：{checkpoint.branch_id}。"
    return {
        "title": tpl["title"],
        "situation_summary": situation,
        "question": tpl["question"],
        "response_kind": tpl["response_kind"],
        "options": list(tpl["options"]),
        "recommended_option": tpl["recommended"],
        "consequence_summary": tpl["consequence"],
        "expires_at": expires_at,
    }


def normalize_response(
    raw: Any, *, response_kind: str, options: list[dict[str, Any]]
) -> dict[str, Any]:
    """Normalize a raw answer into the §16.2 guidance shape (pure, deterministic).

    single/confirm → ``{"decision": <option_id>, ...}``; multi → ``{"decisions":
    [...]}``; free_text → ``{"free_text": ...}``. ``constraints`` (list[str]) and an
    optional ``free_text`` note are preserved. Invalid answers raise ValueError so
    an ungrounded decision never reaches the wait.
    """
    if response_kind not in _RESPONSE_KINDS:
        raise ValueError(f"unknown response_kind {response_kind!r}")
    if not isinstance(raw, dict):
        raise ValueError("response must be an object")
    valid_ids = {o["id"] for o in options}
    constraints = raw.get("constraints", [])
    if not isinstance(constraints, list) or any(not isinstance(c, str) for c in constraints):
        raise ValueError("constraints must be a list of strings")
    note = raw.get("free_text") or raw.get("text") or ""
    if not isinstance(note, str):
        raise ValueError("free_text must be a string")

    if response_kind == "free_text":
        text = raw.get("free_text") or raw.get("text") or ""
        if not isinstance(text, str) or not text.strip():
            raise ValueError("free_text response requires non-empty text")
        return {"free_text": text.strip(), "constraints": list(constraints)}

    if response_kind == "multi":
        decisions = raw.get("decisions") or raw.get("options") or []
        if not isinstance(decisions, list) or not decisions:
            raise ValueError("multi response requires a non-empty decisions list")
        if any(d not in valid_ids for d in decisions):
            raise ValueError("multi response contains an unknown option")
        return {
            "decisions": list(dict.fromkeys(decisions)),
            "constraints": list(constraints),
            "free_text": note,
        }

    # single | confirm
    decision = raw.get("decision") or raw.get("option") or raw.get("option_id")
    if decision not in valid_ids:
        raise ValueError(f"decision {decision!r} is not one of the offered options")
    return {"decision": decision, "constraints": list(constraints), "free_text": note}


class GuidanceManager:
    """Authoritative GuidanceRequest/Response + checkpoint presentation writer (§6.2)."""

    async def _op(self, fn: Callable[[AsyncSession], Awaitable[_T]]) -> _T:
        async with _append_lock():
            for attempt in range(3):
                async with db_module.SessionLocal() as session:
                    try:
                        result = await fn(session)
                        await session.commit()
                        return result
                    except IntegrityError:
                        await session.rollback()
                        if attempt == 2:
                            raise
                        continue
        raise RuntimeError("guidance operation failed after retries")

    @staticmethod
    async def _emit(session: AsyncSession, envelope: EventEnvelope, *, conv_id: str) -> None:
        from polynoia.runtime.coordinator import EventStore

        await EventStore().append(session, envelope, conv_id=conv_id)

    # ── present (detected → presented, gate + optional block) ──────────
    async def present_checkpoint(
        self,
        session_id: str,
        checkpoint_id: str,
        *,
        blocking: bool | None = None,
        expires_at: datetime | None = None,
    ) -> PresentResult | None:
        """Present a detected checkpoint to the user (assist only, §15.5).

        None when the U6 kill switch is off. A critical checkpoint blocks by default
        (maps a RuntimeWaitState); an informational one only prompts (§19.2). The
        prompt passes the Output ReleaseGate before anything is shown — a denied
        prompt is suppressed (``policy_denied``), never released (§31.3).
        """
        if not settings.mediator_checkpoint_enabled:
            return None
        sess = await SESSIONS.get(session_id)
        if sess is None:
            raise ValueError(f"unknown mediator session {session_id!r}")
        if sess.mode != "assist":
            raise ValueError(
                f"session {session_id!r} mode {sess.mode!r} cannot present checkpoints; "
                "only 'assist' is user-visible (§15.5)"
            )
        if sess.status != "active":
            raise ValueError(f"mediator session {session_id!r} is not active")

        async def fn(session: AsyncSession) -> PresentResult:
            cp = await session.get(InteractionCheckpointRow, checkpoint_id)
            if cp is None:
                raise ValueError(f"unknown checkpoint {checkpoint_id!r}")
            if cp.session_id != session_id:
                raise ValueError(f"checkpoint {checkpoint_id!r} belongs to another session")

            # Idempotent replay: an already-presented card is returned as-is, with
            # no re-gate, no duplicate request/wait/event.
            if cp.status == "presented":
                req = await session.scalar(
                    select(GuidanceRequestRow).where(
                        GuidanceRequestRow.checkpoint_id == checkpoint_id
                    )
                )
                wait = await session.scalar(
                    select(RuntimeWaitStateRow).where(
                        RuntimeWaitStateRow.source_object_type == _WAIT_SOURCE,
                        RuntimeWaitStateRow.source_object_id == checkpoint_id,
                    )
                )
                return PresentResult(
                    checkpoint_id=checkpoint_id,
                    status="presented",
                    request_id=req.id if req else None,
                    wait_id=wait.id if wait else None,
                    blocking=wait is not None,
                    expires_at=cp.expires_at,
                    already_presented=True,
                )
            if cp.status != "detected":
                raise ValueError(
                    f"checkpoint {checkpoint_id!r} is {cp.status!r}; only 'detected' can present"
                )

            run = await session.get(RuntimeRunRow, cp.run_id)
            if run is None:
                raise ValueError(f"unknown run {cp.run_id!r}")
            if run.status in RUN_TERMINAL:
                return await self._suppress(session, sess, cp, "run_terminal")
            if cp.branch_id is not None:
                branch = await session.get(RuntimeBranchRow, cp.branch_id)
                if branch is None or branch.status in _BRANCH_STALE:
                    return await self._suppress(session, sess, cp, "branch_stale")

            is_critical = cp.severity == "critical"
            # §14.4 max_pending: ordinary (non-critical) checkpoints wait their turn;
            # a critical governance gate is never suppressed by the pending budget.
            if not is_critical:
                pending = len(
                    (
                        await session.scalars(
                            select(InteractionCheckpointRow).where(
                                InteractionCheckpointRow.run_id == cp.run_id,
                                InteractionCheckpointRow.status == "presented",
                            )
                        )
                    ).all()
                )
                if pending >= _MAX_PENDING:
                    return await self._suppress(session, sess, cp, "already_pending")

            do_block = is_critical if blocking is None else blocking
            expiry = expires_at or (_now() + timedelta(seconds=_PRESENTED_TTL_SECONDS))
            req_fields = build_guidance_request(cp, expires_at=expiry)
            prompt = f"{req_fields['situation_summary']}\n\n{req_fields['question']}"

            # §17 Output Gate: the prompt is a user-visible mediator_utterance. The
            # decision + audit join THIS transaction (§17.5). Deny → suppress.
            recipient = resolve_principal(sess.principal_id)
            decision = await RELEASE_GATE.evaluate(
                channel="mediator_utterance",
                principal=recipient,
                purpose=PURPOSE_WORK,
                candidate_ref=checkpoint_id,
                resource=Resource(
                    resource_type="message",
                    resource_id=checkpoint_id,
                    conv_id=sess.conv_id,
                    owner_principal_id=sess.principal_id,
                ),
                conv_id=sess.conv_id,
                candidate_content=prompt,
                roles=conv_membership_roles(SimpleNamespace(id=sess.conv_id), recipient),
                evidence=[cp.evidence_bundle_id] if cp.evidence_bundle_id else [],
                session=session,
            )
            if not decision.released:
                return await self._suppress(session, sess, cp, "policy_denied")
            released_content = (
                decision.redacted_content
                if decision.action == "redact" and decision.redacted_content is not None
                else prompt
            )

            utterance = MediatorUtteranceRow(
                id=new_id("mediator_utterance"),
                session_id=sess.id,
                principal_id=sess.principal_id,
                kind="checkpoint_prompt",
                evidence_bundle_id=cp.evidence_bundle_id,
                content=released_content,
                release_action=decision.action,
                confidence=1.0,
                model_id=_MODEL_ID,
                prompt_hash=payload_hash({"checkpoint_id": checkpoint_id, "prompt": prompt}),
            )
            session.add(utterance)
            request = GuidanceRequestRow(
                id=new_id("guidance_request"),
                checkpoint_id=checkpoint_id,
                session_id=sess.id,
                run_id=cp.run_id,
                conv_id=sess.conv_id,
                title=req_fields["title"],
                situation_summary=req_fields["situation_summary"],
                question=req_fields["question"],
                response_kind=req_fields["response_kind"],
                options=req_fields["options"],
                recommended_option=req_fields["recommended_option"],
                consequence_summary=req_fields["consequence_summary"],
                required=do_block,
                expires_at=expiry,
            )
            session.add(request)
            await session.flush()

            wait_id: str | None = None
            if do_block:
                # §19.2: a decision-required checkpoint blocks via the durable wait.
                wait_id = await WAITS._create_in_session(
                    session,
                    run_id=cp.run_id,
                    conv_id=sess.conv_id,
                    wait_kind="mediator_checkpoint",
                    source_object_type=_WAIT_SOURCE,
                    source_object_id=checkpoint_id,
                    branch_id=cp.branch_id,
                    payload={
                        "request_id": request.id,
                        "checkpoint_id": checkpoint_id,
                        "question": request.question,
                        "response_kind": request.response_kind,
                    },
                    requested_by_principal_id=sess.principal_id,
                    resume_strategy="same_attempt",
                    expires_at=expiry,
                )

            cp.status = "presented"
            cp.presented_at = _now()
            cp.expires_at = expiry
            cp.suppression_reason = None
            await session.flush()

            await self._emit(
                session,
                EventEnvelope(
                    event_type="mediation.utterance_recorded",
                    aggregate_type="mediator_utterance",
                    aggregate_id=utterance.id,
                    aggregate_seq=0,
                    actor_principal_id=sess.principal_id,
                    correlation_id=sess.root_run_lineage_id,
                    idempotency_key=f"utterance_recorded:{utterance.id}",
                    payload={
                        "utterance_id": utterance.id,
                        "session_id": sess.id,
                        "run_id": cp.run_id,
                        "kind": "checkpoint_prompt",
                        "release_action": decision.action,
                    },
                ),
                conv_id=sess.conv_id,
            )
            await self._emit(
                session,
                EventEnvelope(
                    event_type="mediation.checkpoint_presented",
                    aggregate_type="interaction_checkpoint",
                    aggregate_id=checkpoint_id,
                    aggregate_seq=0,
                    actor_principal_id=sess.principal_id,
                    correlation_id=sess.root_run_lineage_id,
                    idempotency_key=f"checkpoint_presented:{checkpoint_id}",
                    payload={"checkpoint_id": checkpoint_id, "run_id": cp.run_id},
                ),
                conv_id=sess.conv_id,
            )
            await self._emit(
                session,
                EventEnvelope(
                    event_type="guidance.requested",
                    aggregate_type="guidance_request",
                    aggregate_id=request.id,
                    aggregate_seq=0,
                    actor_principal_id=sess.principal_id,
                    correlation_id=sess.root_run_lineage_id,
                    idempotency_key=f"guidance_requested:{request.id}",
                    payload={
                        "request_id": request.id,
                        "checkpoint_id": checkpoint_id,
                        "run_id": cp.run_id,
                    },
                ),
                conv_id=sess.conv_id,
            )
            return PresentResult(
                checkpoint_id=checkpoint_id,
                status="presented",
                request_id=request.id,
                wait_id=wait_id,
                utterance_id=utterance.id,
                blocking=do_block,
                release_action=decision.action,
                expires_at=expiry,
            )

        return await self._op(fn)

    async def _suppress(
        self,
        session: AsyncSession,
        sess: MediatorSessionRow,
        cp: InteractionCheckpointRow,
        reason: str,
    ) -> PresentResult:
        """detected → suppressed with a recorded reason (§17.2). No request/wait."""
        cp.status = "suppressed"
        cp.suppression_reason = reason
        await session.flush()
        await self._emit(
            session,
            EventEnvelope(
                event_type="mediation.checkpoint_resolved",
                aggregate_type="interaction_checkpoint",
                aggregate_id=cp.id,
                aggregate_seq=0,
                actor_principal_id=sess.principal_id,
                correlation_id=sess.root_run_lineage_id,
                idempotency_key=f"checkpoint_suppressed:{cp.id}:{reason}",
                payload={
                    "checkpoint_id": cp.id,
                    "run_id": cp.run_id,
                    "status": "suppressed",
                    "reason": reason,
                },
            ),
            conv_id=sess.conv_id,
        )
        return PresentResult(
            checkpoint_id=cp.id, status="suppressed", suppression_reason=reason
        )

    # ── respond (authenticated, idempotent, normalized → answered) ─────
    async def respond(
        self,
        request_id: str,
        *,
        principal_id: str,
        response: Any,
        client_request_id: str | None = None,
        expected_version: int | None = None,
    ) -> RespondResult:
        """Accept the user's answer: resolve the wait, presented → answered (§16.1).

        Idempotent by ``client_request_id`` (same key + same payload → first result;
        same key + different content → 409). NEVER marks guidance applied (§16.3).
        """

        async def fn(session: AsyncSession) -> RespondResult:
            req = await session.get(GuidanceRequestRow, request_id)
            if req is None:
                raise ValueError(f"unknown guidance request {request_id!r}")
            cp = await session.get(InteractionCheckpointRow, req.checkpoint_id)
            if cp is None:
                raise ValueError(f"unknown checkpoint {req.checkpoint_id!r}")
            sess = await session.get(MediatorSessionRow, cp.session_id)
            if sess is None:
                raise ValueError(f"unknown mediator session {cp.session_id!r}")
            if principal_id != sess.principal_id:
                raise GuidancePermissionError(
                    f"principal {principal_id!r} is not the mediator owner of session {sess.id!r}"
                )

            normalized = normalize_response(
                response, response_kind=req.response_kind, options=req.options
            )
            resp_hash = payload_hash(normalized)

            # §23.6 idempotency: a reused client key returns the first result, or
            # conflicts when the content differs.
            if client_request_id is not None:
                prior = await session.scalar(
                    select(GuidanceResponseRow).where(
                        GuidanceResponseRow.request_id == request_id,
                        GuidanceResponseRow.client_request_id == client_request_id,
                    )
                )
                if prior is not None:
                    if prior.response_hash != resp_hash:
                        raise GuidanceConflictError(
                            f"client_request_id {client_request_id!r} reused with different content"
                        )
                    wait = await self._wait_for(session, cp.id)
                    prior_iv = await session.scalar(
                        select(InterventionRow)
                        .where(InterventionRow.response_id == prior.id)
                        .order_by(InterventionRow.created_at)
                    )
                    return RespondResult(
                        response_id=prior.id,
                        request_id=request_id,
                        checkpoint_id=cp.id,
                        status="answered",
                        response=prior.response,
                        wait_id=wait.id if wait else None,
                        already_responded=True,
                        intervention_id=prior_iv.id if prior_iv else None,
                        injection_mode=prior_iv.injection_mode if prior_iv else None,
                    )

            if cp.status == "answered":
                raise GuidanceConflictError(f"checkpoint {cp.id!r} is already answered")
            if cp.status in _CHECKPOINT_TERMINAL or cp.status == "suppressed":
                raise GuidanceConflictError(f"checkpoint {cp.id!r} is {cp.status!r}")
            if cp.status != "presented":
                raise ValueError(f"checkpoint {cp.id!r} is {cp.status!r}; not presented")

            wait = await self._wait_for(session, cp.id)
            now = _now()
            # Lazy expiry is a durable terminal transition (§12.1): a late answer
            # can never resurrect the wait (INV-13).
            if cp.expires_at is not None and cp.expires_at <= now:
                return await self._expire(session, sess, cp, wait, request_id)

            # §16.1 policy re-evaluate: the guidance is stale if the conversation
            # deletion epoch advanced past the session's captured snapshot (§16.4).
            if (
                settings.governance_deletion_epoch_enabled
                and sess.deletion_epoch_snapshot_id is not None
            ):
                epoch_row = await session.get(
                    DeletionEpochRow, (ScopeType.CONVERSATION.value, sess.conv_id)
                )
                current_epoch = str(epoch_row.epoch) if epoch_row is not None else "0"
                if current_epoch != sess.deletion_epoch_snapshot_id:
                    raise GuidanceConflictError(
                        "deletion epoch advanced; guidance is stale, re-confirm required"
                    )

            resp = GuidanceResponseRow(
                id=new_id("guidance_response"),
                request_id=request_id,
                checkpoint_id=cp.id,
                conv_id=sess.conv_id,
                principal_id=principal_id,
                response=normalized,
                response_hash=resp_hash,
                client_request_id=client_request_id,
                status="accepted",
            )
            session.add(resp)
            await session.flush()

            if wait is not None:
                await WAITS._resolve_in_session(
                    session,
                    wait_id=wait.id,
                    response=normalized,
                    status="answered",
                    principal_id=principal_id,
                    expected_version=expected_version,
                )
            cp.status = "answered"
            cp.resolved_at = now
            await session.flush()

            await self._emit(
                session,
                EventEnvelope(
                    event_type="guidance.responded",
                    aggregate_type="guidance_response",
                    aggregate_id=resp.id,
                    aggregate_seq=0,
                    actor_principal_id=principal_id,
                    correlation_id=sess.root_run_lineage_id,
                    idempotency_key=f"guidance_responded:{resp.id}",
                    payload={
                        "response_id": resp.id,
                        "request_id": request_id,
                        "checkpoint_id": cp.id,
                        "run_id": cp.run_id,
                        "status": "accepted",
                    },
                ),
                conv_id=sess.conv_id,
            )
            await self._emit_resolved(session, sess, cp, "answered", "guidance_accepted")
            # §22.6 (U7): response + Intervention + ledger events/outbox commit in
            # ONE transaction. An ambiguous/stale target or a denied guide gate
            # queues nothing (the answer still stands); the user can then target
            # a branch explicitly via the intervention API.
            iv = await INTERVENTIONS.queue_in_session(
                session, resp=resp, req=req, cp=cp, sess=sess
            )
            return RespondResult(
                response_id=resp.id,
                request_id=request_id,
                checkpoint_id=cp.id,
                status="answered",
                response=normalized,
                wait_id=wait.id if wait else None,
                intervention_id=iv.id if iv is not None else None,
                injection_mode=iv.injection_mode if iv is not None else None,
            )

        return await self._op(fn)

    # ── dismiss / snooze (presented → dismissed) ───────────────────────
    async def dismiss(self, checkpoint_id: str, *, principal_id: str) -> ResolveOutcome:
        """User closes the card: presented → dismissed, wait dismissed (§17.2)."""
        return await self._resolve_presented(
            checkpoint_id, principal_id, reason="user_dismissed"
        )

    async def snooze(self, checkpoint_id: str, *, principal_id: str) -> ResolveOutcome:
        """“本次任务不再提醒类似问题” (§21.4): dismiss the card; the detector's
        same_signature_cooldown (§14.4) then suppresses re-asking the same signature.
        """
        return await self._resolve_presented(checkpoint_id, principal_id, reason="user_snoozed")

    async def _resolve_presented(
        self, checkpoint_id: str, principal_id: str, *, reason: str
    ) -> ResolveOutcome:
        async def fn(session: AsyncSession) -> ResolveOutcome:
            cp = await session.get(InteractionCheckpointRow, checkpoint_id)
            if cp is None:
                raise ValueError(f"unknown checkpoint {checkpoint_id!r}")
            sess = await session.get(MediatorSessionRow, cp.session_id)
            if sess is None:
                raise ValueError(f"unknown mediator session {cp.session_id!r}")
            if principal_id != sess.principal_id:
                raise GuidancePermissionError(
                    f"principal {principal_id!r} is not the mediator owner of session {sess.id!r}"
                )
            wait = await self._wait_for(session, cp.id)
            if cp.status == "dismissed":
                return ResolveOutcome(
                    checkpoint_id=cp.id,
                    status="dismissed",
                    wait_id=wait.id if wait else None,
                    already_resolved=True,
                )
            if cp.status != "presented":
                raise GuidanceConflictError(
                    f"checkpoint {checkpoint_id!r} is {cp.status!r}; only 'presented' can dismiss"
                )
            if wait is not None:
                await WAITS._resolve_in_session(
                    session, wait_id=wait.id, status="dismissed", principal_id=principal_id
                )
            cp.status = "dismissed"
            cp.resolved_at = _now()
            await session.flush()
            await self._emit_resolved(session, sess, cp, "dismissed", reason)
            return ResolveOutcome(
                checkpoint_id=cp.id, status="dismissed", wait_id=wait.id if wait else None
            )

        return await self._op(fn)

    async def _expire(
        self,
        session: AsyncSession,
        sess: MediatorSessionRow,
        cp: InteractionCheckpointRow,
        wait: RuntimeWaitStateRow | None,
        request_id: str,
    ) -> RespondResult:
        if wait is not None:
            await WAITS._resolve_in_session(session, wait_id=wait.id, status="expired")
        cp.status = "expired"
        cp.resolved_at = _now()
        await session.flush()
        await self._emit_resolved(session, sess, cp, "expired", "ttl_expired")
        return RespondResult(
            response_id=None,
            request_id=request_id,
            checkpoint_id=cp.id,
            status="expired",
            response={},
            wait_id=wait.id if wait else None,
        )

    async def _emit_resolved(
        self,
        session: AsyncSession,
        sess: MediatorSessionRow,
        cp: InteractionCheckpointRow,
        status: str,
        reason: str,
    ) -> None:
        await self._emit(
            session,
            EventEnvelope(
                event_type="mediation.checkpoint_resolved",
                aggregate_type="interaction_checkpoint",
                aggregate_id=cp.id,
                aggregate_seq=0,
                actor_principal_id=sess.principal_id,
                correlation_id=sess.root_run_lineage_id,
                idempotency_key=f"checkpoint_resolved:{cp.id}:{status}",
                payload={
                    "checkpoint_id": cp.id,
                    "run_id": cp.run_id,
                    "status": status,
                    "reason": reason,
                },
            ),
            conv_id=sess.conv_id,
        )

    @staticmethod
    async def _wait_for(
        session: AsyncSession, checkpoint_id: str
    ) -> RuntimeWaitStateRow | None:
        return await session.scalar(
            select(RuntimeWaitStateRow).where(
                RuntimeWaitStateRow.source_object_type == _WAIT_SOURCE,
                RuntimeWaitStateRow.source_object_id == checkpoint_id,
            )
        )

    # ── read-only projections (Inspector / API / recovery) ─────────────
    async def get_request(self, request_id: str) -> GuidanceRequestRow | None:
        async with db_module.SessionLocal() as session:
            return await session.get(GuidanceRequestRow, request_id)

    async def get_request_for_checkpoint(self, checkpoint_id: str) -> GuidanceRequestRow | None:
        async with db_module.SessionLocal() as session:
            return await session.scalar(
                select(GuidanceRequestRow).where(
                    GuidanceRequestRow.checkpoint_id == checkpoint_id
                )
            )

    async def list_responses(self, request_id: str) -> list[GuidanceResponseRow]:
        async with db_module.SessionLocal() as session:
            return list(
                (
                    await session.scalars(
                        select(GuidanceResponseRow)
                        .where(GuidanceResponseRow.request_id == request_id)
                        .order_by(GuidanceResponseRow.created_at)
                    )
                ).all()
            )

    async def list_presented(self, run_id: str) -> list[InteractionCheckpointRow]:
        """Presented (pending) checkpoints for a Run — the restart-recovery input
        (§21.7, U6-c)."""
        async with db_module.SessionLocal() as session:
            return list(
                (
                    await session.scalars(
                        select(InteractionCheckpointRow)
                        .where(
                            InteractionCheckpointRow.run_id == run_id,
                            InteractionCheckpointRow.status == "presented",
                        )
                        .order_by(InteractionCheckpointRow.presented_at)
                    )
                ).all()
            )

    async def get_checkpoint_card(self, checkpoint_id: str) -> dict[str, Any] | None:
        """The full checkpoint card projection for the UI / API (§21.4-21.5).

        Makes 已回答 ≠ 已应用 explicit: ``answered`` reflects the checkpoint state,
        while ``applied`` is True only once a typed Intervention (U7) has actually
        been injected into / acknowledged by the worker — never merely because
        the user answered (§16.3).
        """
        from polynoia.mediation.checkpoint import _checkpoint_dict

        async with db_module.SessionLocal() as session:
            cp = await session.get(InteractionCheckpointRow, checkpoint_id)
            if cp is None:
                return None
            req = await session.scalar(
                select(GuidanceRequestRow).where(
                    GuidanceRequestRow.checkpoint_id == checkpoint_id
                )
            )
            wait = await self._wait_for(session, checkpoint_id)
            interventions = list(
                (
                    await session.scalars(
                        select(InterventionRow)
                        .where(InterventionRow.checkpoint_id == checkpoint_id)
                        .order_by(InterventionRow.created_at)
                    )
                ).all()
            )
            request = None
            if req is not None:
                request = {
                    "id": req.id,
                    "title": req.title,
                    "situation_summary": req.situation_summary,
                    "question": req.question,
                    "response_kind": req.response_kind,
                    "options": req.options,
                    "recommended_option": req.recommended_option,
                    "consequence_summary": req.consequence_summary,
                    "required": req.required,
                    "expires_at": req.expires_at.isoformat() + "Z" if req.expires_at else None,
                }
            applied = any(iv.status in ("injected", "acknowledged") for iv in interventions)
            return {
                "checkpoint": _checkpoint_dict(cp),
                "request": request,
                "wait": (
                    {"id": wait.id, "status": wait.status, "wait_kind": wait.wait_kind}
                    if wait is not None
                    else None
                ),
                "status": cp.status,
                "answered": cp.status == "answered",
                "applied": applied,
                "receipt": (
                    "applied" if applied else ("answered" if cp.status == "answered" else cp.status)
                ),
                "interventions": [intervention_summary(iv) for iv in interventions],
            }

    async def recover_pending(self, run_id: str | None = None) -> dict[str, Any]:
        """Restart recovery for presented checkpoints (§21.7, §23.4).

        The durable WaitState + checkpoint survive a restart, so a still-valid card
        is simply rebuilt from :meth:`get_checkpoint_card`. A presented checkpoint
        whose Run reached a terminal state (or whose TTL elapsed) is expired here —
        its wait resolved ``expired`` — so a stale card never blocks forever.
        Idempotent and harness/scanner-driven; it never resumes a Run on its own.
        """

        async def fn(session: AsyncSession) -> dict[str, Any]:
            q = select(InteractionCheckpointRow).where(
                InteractionCheckpointRow.status == "presented"
            )
            if run_id is not None:
                q = q.where(InteractionCheckpointRow.run_id == run_id)
            rows = list((await session.scalars(q)).all())
            now = _now()
            expired: list[str] = []
            kept: list[str] = []
            for cp in rows:
                run = await session.get(RuntimeRunRow, cp.run_id)
                stale = (
                    run is None
                    or run.status in RUN_TERMINAL
                    or (cp.expires_at is not None and cp.expires_at <= now)
                )
                if not stale:
                    kept.append(cp.id)
                    continue
                wait = await self._wait_for(session, cp.id)
                if wait is not None:
                    await WAITS._resolve_in_session(session, wait_id=wait.id, status="expired")
                cp.status = "expired"
                cp.resolved_at = now
                await session.flush()
                sess = await session.get(MediatorSessionRow, cp.session_id)
                if sess is not None:
                    await self._emit_resolved(session, sess, cp, "expired", "restart_recovery")
                expired.append(cp.id)
            return {"expired": expired, "kept": kept}

        return await self._op(fn)


# Process-wide guidance manager singleton.
GUIDANCE = GuidanceManager()