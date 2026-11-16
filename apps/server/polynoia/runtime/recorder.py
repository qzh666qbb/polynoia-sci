"""U2 bypass Runtime Recorder (系统总体设计 §30 U2: 当前路径旁路记录事件).

Translates the legacy execution signals already emitted by
``storage.repo.domain_events`` into Runtime Ledger facts:

* ``user/message``      → root Run (§22.1)
* ``task/dispatched``   → Branch lane within the Run (§7.3.5)
* ``create_polynoia_turn`` → Attempt + initial Envelope (§7.3.6)
* ``finish_polynoia_turn`` → terminal Attempt + Envelope, Branch/Run head advance

Two hard guarantees:

1. **旁路记录不改变业务行为** — every entry point is wrapped so ANY failure
   (including a ledger bug) is swallowed and logged at debug. The legacy fact has
   already committed before the recorder runs; the recorder never gates, blocks
   or rewrites it. A kill switch (``settings.runtime_ledger_enabled``) no-ops the
   whole path (§31.3).
2. **Restart-safe resolution** — Run/Branch/Attempt placement is resolved from
   the ledger itself (queries by turn id / lane key), never from an in-memory
   map, so a timeline can be reconstructed and continued across restarts.
"""

from __future__ import annotations

import functools
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from polynoia.governance.principals import DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID
from polynoia.runtime.coordinator import COORDINATOR
from polynoia.settings import settings

logger = logging.getLogger(__name__)


def _enabled() -> bool:
    return bool(getattr(settings, "runtime_ledger_enabled", True))


def _isolated[T](fn: Callable[..., Awaitable[T]]) -> Callable[..., Awaitable[T | None]]:
    """Flag-gate + swallow every exception so the bypass can never break a turn."""

    @functools.wraps(fn)
    async def wrapper(*args: Any, **kwargs: Any) -> T | None:
        if not _enabled():
            return None
        try:
            return await fn(*args, **kwargs)
        except Exception:  # bypass must never escape into the business path
            logger.debug("runtime ledger bypass %s failed", fn.__name__, exc_info=True)
            return None

    return wrapper


async def _resolve_run_and_branch(conv_id: str, turn_id: str) -> tuple[str | None, str | None]:
    """Find the Run (and lane, if already opened) a turn id belongs to."""
    attempt = await COORDINATOR.get_attempt_by_turn(turn_id)
    if attempt is not None:
        return attempt.run_id, attempt.branch_id
    run = await COORDINATOR.get_run_by_root_turn(conv_id, turn_id)
    if run is not None:
        branch = await COORDINATOR.get_branch_by_lane(run.id, turn_id)
        return run.id, branch.id if branch is not None else None
    return None, None


@_isolated
async def observe_conversation_event(event: dict[str, Any]) -> None:
    """Route a committed Conversation Stream event into the ledger.

    Only the structural signals (root trigger + dispatch) are ledgered in U2;
    ``agent/start`` is covered by the turn tap, and ``tool/call`` /
    ``assistant/message`` become Effect / Trace facts in U3 / U4.
    """
    event_type = event.get("event_type")
    conv_id = event.get("conv_id")
    turn_id = event.get("turn_id")
    if not conv_id or not turn_id:
        return
    if event_type == "user/message":
        await COORDINATOR.create_root_run(
            conv_id=conv_id,
            root_turn_id=turn_id,
            trigger_message_id=event.get("message_id"),
            purpose="work",
            policy_subject_id=DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID,
        )
    elif event_type == "task/dispatched":
        payload = event.get("payload") or {}
        worker_agent_id = payload.get("agent_id")
        worker_turn_id = payload.get("worker_turn_id")
        if not worker_agent_id or not worker_turn_id:
            return
        run_id, parent_branch_id = await _resolve_run_and_branch(conv_id, turn_id)
        if run_id is None:
            # Dispatcher turn not ledgered yet (out-of-order signal) → anchor a
            # root Run on it so the worker still has a lineage.
            run_id = await COORDINATOR.create_root_run(
                conv_id=conv_id, root_turn_id=turn_id
            )
        await COORDINATOR.create_branch(
            run_id=run_id,
            conv_id=conv_id,
            agent_id=worker_agent_id,
            lane_key=worker_turn_id,
            task_id=event.get("task_id"),
            parent_branch_id=parent_branch_id,
        )


@_isolated
async def observe_turn_started(
    *,
    turn_id: str,
    conv_id: str,
    agent_id: str,
    user_message_id: str | None = None,
    parent_turn_id: str | None = None,
    retry_of_turn_id: str | None = None,
    start_commit_sha: str | None = None,
    input_json: dict[str, Any] | None = None,
) -> None:
    """Place + record an Attempt for a freshly created Polynoia turn."""
    run_id: str | None
    branch_id: str | None
    attempt_no = 1

    # 1. Worker retry → a NEW Attempt on the SAME Branch (§7.3.6).
    if retry_of_turn_id:
        prev = await COORDINATOR.get_attempt_by_turn(retry_of_turn_id)
        if prev is not None:
            run_id, branch_id, attempt_no = prev.run_id, prev.branch_id, prev.attempt_no + 1
            await COORDINATOR.start_attempt(
                run_id=run_id,
                branch_id=branch_id,
                conv_id=conv_id,
                turn_id=turn_id,
                agent_id=agent_id,
                attempt_no=attempt_no,
                retry_of_turn_id=retry_of_turn_id,
                start_commit_sha=start_commit_sha,
            )
            return

    # 2. This turn IS a root trigger (orchestrator / direct lane).
    run = await COORDINATOR.get_run_by_root_turn(conv_id, turn_id)
    if run is not None:
        branch_id = await COORDINATOR.create_branch(
            run_id=run.id, conv_id=conv_id, agent_id=agent_id, lane_key=turn_id
        )
        await COORDINATOR.start_attempt(
            run_id=run.id,
            branch_id=branch_id,
            conv_id=conv_id,
            turn_id=turn_id,
            agent_id=agent_id,
            start_commit_sha=start_commit_sha,
        )
        return

    # 3. A worker lane pre-created by task/dispatched (lane_key == this turn).
    branch = await COORDINATOR.get_branch_by_lane_key(conv_id, turn_id)
    if branch is not None:
        await COORDINATOR.start_attempt(
            run_id=branch.run_id,
            branch_id=branch.id,
            conv_id=conv_id,
            turn_id=turn_id,
            agent_id=agent_id,
            start_commit_sha=start_commit_sha,
        )
        return

    # 4. Mention-relay / handoff chain: attach to the parent turn's Run.
    if parent_turn_id:
        run_id, parent_branch_id = await _resolve_run_and_branch(conv_id, parent_turn_id)
        if run_id is not None:
            branch_id = await COORDINATOR.create_branch(
                run_id=run_id,
                conv_id=conv_id,
                agent_id=agent_id,
                lane_key=turn_id,
                parent_branch_id=parent_branch_id,
            )
            await COORDINATOR.start_attempt(
                run_id=run_id,
                branch_id=branch_id,
                conv_id=conv_id,
                turn_id=turn_id,
                agent_id=agent_id,
                start_commit_sha=start_commit_sha,
            )
            return

    # 5. Fallback: an untriggered turn (e.g. a summary nudge with no parent).
    #    Anchor a root Run on it so every Agent task is still locatable.
    run_id = await COORDINATOR.create_root_run(
        conv_id=conv_id, root_turn_id=turn_id, trigger_message_id=user_message_id
    )
    branch_id = await COORDINATOR.create_branch(
        run_id=run_id, conv_id=conv_id, agent_id=agent_id, lane_key=turn_id
    )
    await COORDINATOR.start_attempt(
        run_id=run_id,
        branch_id=branch_id,
        conv_id=conv_id,
        turn_id=turn_id,
        agent_id=agent_id,
        start_commit_sha=start_commit_sha,
    )


@_isolated
async def observe_turn_finished(
    *, turn_id: str, status: str, end_commit_sha: str | None = None
) -> None:
    """Terminalize the Attempt for a finished Polynoia turn."""
    await COORDINATOR.finish_attempt(
        turn_id=turn_id, status=status, end_commit_sha=end_commit_sha
    )
    from polynoia.runtime import bindings

    await bindings.freeze_turn_binding(turn_id)


@_isolated
async def observe_ask_registered(
    *,
    conv_id: str,
    turn_id: str,
    ask_id: str,
    agent_id: str,
    title: str | None = None,
    questions: Any = None,
) -> None:
    """U3 double-write: mirror a blocking ask_user into a durable WaitState (§12.4).

    The legacy in-memory ask registry stays authoritative for waking the suspended
    tool; this only adds a restart-safe, idempotent wait keyed on the ask card. The
    Run/Branch are resolved from the ledger by turn id (never an in-memory map), so
    the wait survives a restart. Gated by ``runtime_wait_durable_enabled``.
    """
    if not getattr(settings, "runtime_wait_durable_enabled", True):
        return
    run_id, branch_id = await _resolve_run_and_branch(conv_id, turn_id)
    if run_id is None:
        return  # turn not ledgered yet; the legacy registry still drives the ask
    from polynoia.runtime.wait_states import WAITS

    await WAITS.create(
        run_id=run_id,
        conv_id=conv_id,
        branch_id=branch_id,
        wait_kind="ask_user",
        source_object_type="ask_form",
        source_object_id=ask_id,
        payload={"agent_id": agent_id, "title": title, "questions": questions},
    )


@_isolated
async def observe_cost_signal(*, conv_id: str, signal: dict[str, Any]) -> None:
    """Bypass-record a read-only cost-deviation observation (CogitoAgent P0-3).

    A shadow signal only — it never gates or blocks the Run. Idempotent per
    (conv, day) so re-observation does not spam the ledger; the live GET endpoint
    always recomputes fresh from the budget buckets.
    """
    from polynoia.runtime.coordinator import EventStore
    from polynoia.runtime.events import EventEnvelope
    from polynoia.storage.db import SessionLocal

    day = signal.get("day") or ""
    async with SessionLocal() as session:
        await EventStore().append(
            session,
            EventEnvelope(
                event_type="mediation.cost_signal_observed",
                aggregate_type="conversation",
                aggregate_id=conv_id,
                aggregate_seq=0,
                actor_principal_id=DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID,
                correlation_id=conv_id,
                idempotency_key=f"cost_signal:{conv_id}:{day}",
                payload=dict(signal),
            ),
            conv_id=conv_id,
        )
        await session.commit()


@_isolated
async def observe_vote_tallied(
    *, conv_id: str, vote_id: str, result: dict[str, Any]
) -> None:
    """Bypass-record a findings-review panel consensus (CogitoAgent P0-2).

    A multi-agent consensus SIGNAL, never a correctness proof, and never a gate.
    Idempotent per (conv, vote_id) so re-settling a burst does not duplicate the
    ledger fact. The full result (counts, minority reasons, abstentions, missing
    voters, consensus_label) is archived verbatim for audit / offline benchmark.
    """
    from polynoia.runtime.coordinator import EventStore
    from polynoia.runtime.events import EventEnvelope
    from polynoia.storage.db import SessionLocal

    payload = dict(result)
    payload["conv_id"] = conv_id
    payload["vote_id"] = vote_id
    async with SessionLocal() as session:
        await EventStore().append(
            session,
            EventEnvelope(
                event_type="runtime.vote_tallied",
                aggregate_type="conversation",
                aggregate_id=conv_id,
                aggregate_seq=0,
                actor_principal_id=DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID,
                correlation_id=conv_id,
                idempotency_key=f"vote_tally:{conv_id}:{vote_id}",
                payload=payload,
            ),
            conv_id=conv_id,
        )
        await session.commit()


@_isolated
async def observe_science_output(*, conv_id: str, output: dict[str, Any]) -> None:
    """Bypass-record a normalized science-output presentation fact (ErgalicsStudio P0-3).

    A presentation / audit signal only - it never gates or blocks the run.
    Idempotent per (conv, output hash) so re-recording the same result does not
    duplicate the ledger fact. The live GET endpoint always recomputes fresh from
    the ledger; this only archives the normalized strip (with its provenance
    caliber) for audit / offline benchmark.
    """
    from polynoia.runtime.coordinator import EventStore
    from polynoia.runtime.events import EventEnvelope
    from polynoia.storage.db import SessionLocal

    payload = dict(output)
    payload["conv_id"] = conv_id
    output_hash = output.get("hash") or ""
    async with SessionLocal() as session:
        await EventStore().append(
            session,
            EventEnvelope(
                event_type="runtime.science_output_observed",
                aggregate_type="conversation",
                aggregate_id=conv_id,
                aggregate_seq=0,
                actor_principal_id=DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID,
                correlation_id=conv_id,
                idempotency_key=f"science_output:{conv_id}:{output_hash}",
                payload=payload,
            ),
            conv_id=conv_id,
        )
        await session.commit()


@_isolated
async def observe_ask_answered(
    *, conv_id: str, ask_id: str, answer: str, principal_id: str | None = None
) -> None:
    """U3 double-write: atomically resolve the WaitState for an answered ask.

    Idempotent (INV-13): repeated answer POSTs replay the first terminal result and
    never re-answer. Scoped to the owning conversation so a guessed ask id from a
    different conv cannot resolve it.
    """
    if not getattr(settings, "runtime_wait_durable_enabled", True):
        return
    from polynoia.runtime.wait_states import WAITS

    wait = await WAITS.get_by_source("ask_form", ask_id)
    if wait is None or wait.conv_id != conv_id:
        return
    await WAITS.resolve(
        wait_id=wait.id, response={"answer": answer}, principal_id=principal_id
    )