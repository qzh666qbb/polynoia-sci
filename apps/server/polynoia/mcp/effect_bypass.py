"""U3 Effect Ledger bypass + U7 pre-effect gate for MCP tool execution
(系统总体设计 §14, §17.5, §30 U3/U7).

U3 baseline: records an Effect around each approved tool execution. L0/L1 tools
stay observe-only — a ledger failure never changes their result or exception.

U7 upgrade (§14.4 L3, §17.5): high-risk shell forms are classified L3 and gated
BEFORE dispatch — a ReleaseDecision must commit first; deny (or a gate error)
rejects the tool without executing it. The human approval floor lives in
``approval_policy.classify_tool`` (L3 asks in every mode, incl. full_access);
this gate adds the policy/deletion-epoch layer. Kill switch:
``runtime_effect_guard_enabled=0`` restores the observe-only U3 behavior.

§22.2 discipline: the DB transaction only prepares/dispatches; the external call
holds NO DB transaction; the receipt commits independently afterwards. A bounded
execution timeout is a lost-contact window -> ``unknown`` (INV-09), never a clean
failure, because the tool may have partially run.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from polynoia.domain.entities import new_ulid
from polynoia.settings import settings

logger = logging.getLogger(__name__)

# Per-MCP-process identity. The adapter spawns one MCP subprocess per turn/attempt,
# so this nonce scopes idempotency keys to the current execution session: an
# identical retry within the session dedups, a new turn/attempt gets a fresh key.
_SESSION_ID = new_ulid()

_SUMMARY_KEYS = ("kind", "commit_sha", "path", "error", "exit_code")


def _enabled() -> bool:
    return bool(getattr(settings, "runtime_effect_ledger_enabled", True))


def _guard_enabled() -> bool:
    return bool(getattr(settings, "runtime_effect_guard_enabled", True))


def _args_hash(arguments: dict[str, Any]) -> str:
    try:
        canonical = json.dumps(arguments, sort_keys=True, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        canonical = repr(arguments)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32]


def _risk_and_policy(impl: Any, name: str, arguments: dict[str, Any]) -> tuple[str, str]:
    """Deterministic §14.4 classification (U7).

    Concurrent-safe readers are L0/idempotent; high-risk shell forms (irreversible
    / host-level / external-publish) are L3/never — gated before dispatch and
    never auto-retried. Everything else stays a local compensable L1 write.
    """
    if getattr(impl, "is_concurrent_safe", False):
        return "L0", "idempotent"
    if name in {"bash", "run_background"}:
        from polynoia.approval_policy import high_risk_shell

        if high_risk_shell(arguments.get("command")):
            return "L3", "never"
    return "L1", "conditional"


def _summary(result: Any) -> dict[str, Any]:
    if isinstance(result, dict):
        return {k: result[k] for k in _SUMMARY_KEYS if k in result}
    return {}


async def _safe(coro: Awaitable[Any]) -> None:
    """Await a ledger receipt, swallowing any error so it never masks the tool."""
    try:
        await coro
    except Exception:  # bypass must never escape into the business path
        logger.debug("effect ledger receipt failed", exc_info=True)


async def _pre_effect_gate(
    ctx: Any, name: str, arguments: dict[str, Any], effect_id: str
) -> str | None:
    """§17.5 pre-effect gate for L3: commit a ReleaseDecision BEFORE dispatch.

    The human already approved this exact call upstream (the L3 approval floor
    asks in every mode); this gate adds the policy + deletion-epoch layer and
    records the audited decision. Fail-CLOSED: a deny OR a gate error rejects the
    tool — an L3 effect is never dispatched without a committed allow decision.
    Returns a rejection reason, or None to proceed.
    """
    from polynoia.runtime.effects import EFFECTS

    try:
        from polynoia.governance.memory import PURPOSE_WORK, conv_membership_roles
        from polynoia.governance.policy import Resource
        from polynoia.governance.principals import default_local_human_principal
        from polynoia.governance.release import RELEASE_GATE
        from polynoia.storage import db as db_module
        from polynoia.storage.models import ConversationRow

        candidate = json.dumps(
            {"tool": name, "args": arguments}, sort_keys=True, ensure_ascii=False, default=str
        )
        async with db_module.SessionLocal() as session:
            conv = await session.get(ConversationRow, ctx.conv_id)
            recipient = default_local_human_principal()
            decision = await RELEASE_GATE.evaluate(
                channel="external_tool",
                principal=recipient,
                purpose=PURPOSE_WORK,
                candidate_ref=effect_id,
                resource=Resource(
                    resource_type="artifact",
                    resource_id=effect_id,
                    conv_id=ctx.conv_id,
                    owner_principal_id=recipient.id,
                ),
                conv_id=ctx.conv_id,
                candidate_content=candidate,
                roles=conv_membership_roles(conv, recipient),
                session=session,
            )
            # The decision commits BEFORE the effect may dispatch (§17.5).
            await session.commit()
        if not decision.released:
            await _safe(EFFECTS.reject(effect_id, error_code="PreEffectGateDenied"))
            return "high-risk effect denied by release gate; tool was not executed"
        return None
    except Exception:
        logger.debug("pre-effect gate failed for %s", name, exc_info=True)
        await _safe(EFFECTS.reject(effect_id, error_code="PreEffectGateError"))
        return "pre-effect gate unavailable; high-risk tool was not executed"


async def execute_with_ledger(
    *,
    ctx: Any,
    impl: Any,
    arguments: dict[str, Any],
    name: str,
    execute: Callable[[], Awaitable[dict[str, Any]]],
) -> dict[str, Any]:
    """Run ``execute()`` while recording an Effect.

    L0/L1: NEVER alters the outcome (observe-only). L3 with the guard on: a
    committed ReleaseDecision is required BEFORE dispatch — deny/error rejects
    the tool without executing it (§17.5). ``execute`` is a factory (not a started
    coroutine) so the ledger prepare happens BEFORE the external call, and an
    unrecorded fallback never leaks a coroutine.
    """
    # human_wait tools are Waits (recorded via WaitState), not side-effects (§14.1).
    if not _enabled() or getattr(impl, "human_wait", False):
        return await execute()

    risk, policy = _risk_and_policy(impl, name, arguments)
    gated = risk == "L3" and _guard_enabled()
    try:
        from polynoia.runtime.coordinator import COORDINATOR
        from polynoia.runtime.effects import EFFECTS

        worker = ctx.turn_agent_id or ctx.agent_id
        branch = await COORDINATOR.get_active_branch_for_agent(ctx.conv_id, worker)
        if branch is None:
            # No live lane → L0/L1 run unrecorded; an L3 effect is STILL gated
            # (fail-closed) even without a ledger row to attach the decision to.
            if gated:
                ref = f"unledgered:{_SESSION_ID}:{name}:{_args_hash(arguments)}"
                reason = await _pre_effect_gate(ctx, name, arguments, ref)
                if reason:
                    return {"kind": "rejected", "error": reason, "tool": name}
            return await execute()
        request_hash = _args_hash(arguments)
        handle = await EFFECTS.prepare(
            run_id=branch.run_id,
            conv_id=ctx.conv_id,
            branch_id=branch.id,
            effect_kind="tool",
            target_system="mcp",
            operation=name,
            idempotency_key=f"{_SESSION_ID}:{name}:{request_hash}",
            request_hash=request_hash,
            retry_policy=policy,
            risk_level=risk,
        )
        if gated:
            reason = await _pre_effect_gate(ctx, name, arguments, handle.effect_id)
            if reason:
                return {"kind": "rejected", "error": reason, "tool": name}
        await EFFECTS.dispatch(handle.effect_id)
    except Exception:
        if gated:
            # Fail-CLOSED for L3: a ledger setup error must not let a high-risk
            # effect run ungated (§17.5). L0/L1 keep the observe-only fallback.
            return {
                "kind": "rejected",
                "error": "effect ledger unavailable; high-risk tool was not executed",
                "tool": name,
            }
        logger.debug("effect ledger prepare/dispatch failed for %s", name, exc_info=True)
        return await execute()

    effect_id = handle.effect_id
    try:
        result = await execute()
    except Exception as exc:
        await _safe(EFFECTS.fail(effect_id, error_code=type(exc).__name__))
        raise
    if isinstance(result, dict) and result.get("timed_out"):
        await _safe(EFFECTS.mark_unknown(effect_id, risk=risk))
    else:
        await _safe(EFFECTS.complete(effect_id, result_summary=_summary(result)))
    return result