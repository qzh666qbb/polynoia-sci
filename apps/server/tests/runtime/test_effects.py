"""U3 Effect Ledger tests (系统总体设计 §14, INV-09, §13.4 fencing).

Freeze the side-effect contract: idempotent prepare, the prepared->dispatched->
terminal state machine, unknown NEVER auto-retries (INV-09) and only a reconcile
clears it, retry_policy gates failed->dispatched, compensation edges, and Effect
dispatch honors fencing.
"""

from __future__ import annotations

import pytest

from polynoia.runtime.coordinator import COORDINATOR as C
from polynoia.runtime.effects import EFFECTS, EffectConflictError
from polynoia.runtime.leases import LEASES, StaleFencingError
from polynoia.storage.bootstrap import bootstrap_db
from polynoia.storage.db import Base, engine


@pytest.fixture
async def fresh_db():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await bootstrap_db()
    yield


async def _run(conv: str = "c1", lane: str = "t-root") -> str:
    return await C.create_root_run(conv_id=conv, root_turn_id=lane)


async def _prepare(rid: str, *, key: str = "k1", operation: str = "bash", **kw):
    return await EFFECTS.prepare(
        run_id=rid,
        conv_id="c1",
        effect_kind="tool",
        target_system="mcp",
        operation=operation,
        idempotency_key=key,
        **kw,
    )


async def test_prepare_idempotent_per_key(fresh_db) -> None:
    rid = await _run()
    h1 = await _prepare(rid, key="dup")
    h2 = await _prepare(rid, key="dup")
    assert h1.created is True and h2.created is False
    assert h1.effect_id == h2.effect_id
    assert len(await EFFECTS.list_for_run(rid)) == 1
    prepared = [
        e for e in await C.list_events(conv_id="c1") if e.event_type == "runtime.effect_prepared"
    ]
    assert len(prepared) == 1


async def test_prepare_distinct_keys_are_distinct_effects(fresh_db) -> None:
    rid = await _run()
    h1 = await _prepare(rid, key="a")
    h2 = await _prepare(rid, key="b")
    assert h1.effect_id != h2.effect_id
    assert len(await EFFECTS.list_for_run(rid)) == 2


async def test_prepare_unknown_run_raises(fresh_db) -> None:
    with pytest.raises(ValueError):
        await _prepare("run_missing")


async def test_dispatch_then_complete(fresh_db) -> None:
    rid = await _run()
    h = await _prepare(rid)
    assert await EFFECTS.dispatch(h.effect_id, provider_operation_id="op-1") is True
    eff = await EFFECTS.get(h.effect_id)
    assert eff.status == "dispatched" and eff.provider_operation_id == "op-1"
    assert await EFFECTS.complete(h.effect_id, response_hash="sha256:abc") is True
    eff = await EFFECTS.get(h.effect_id)
    assert eff.status == "completed" and eff.response_hash == "sha256:abc"
    assert eff.completed_at is not None


async def test_dispatch_then_fail(fresh_db) -> None:
    rid = await _run()
    h = await _prepare(rid)
    await EFFECTS.dispatch(h.effect_id)
    assert await EFFECTS.fail(h.effect_id, error_code="E_IO") is True
    eff = await EFFECTS.get(h.effect_id)
    assert eff.status == "failed" and eff.error_code == "E_IO"


async def test_dispatch_is_idempotent_noop(fresh_db) -> None:
    rid = await _run()
    h = await _prepare(rid)
    assert await EFFECTS.dispatch(h.effect_id) is True
    assert await EFFECTS.dispatch(h.effect_id) is False  # already in flight
    dispatched = [
        e for e in await C.list_events(conv_id="c1") if e.event_type == "runtime.effect_dispatched"
    ]
    assert len(dispatched) == 1


async def test_complete_only_from_dispatched(fresh_db) -> None:
    rid = await _run()
    h = await _prepare(rid)
    assert await EFFECTS.complete(h.effect_id) is False  # still prepared
    assert (await EFFECTS.get(h.effect_id)).status == "prepared"


async def test_unknown_blocks_auto_retry(fresh_db) -> None:
    """INV-09: a lost-contact effect must NOT be blindly re-dispatched."""
    rid = await _run()
    h = await _prepare(rid, retry_policy="idempotent")
    await EFFECTS.dispatch(h.effect_id)
    assert await EFFECTS.mark_unknown(h.effect_id, risk="L2") is True
    eff = await EFFECTS.get(h.effect_id)
    assert eff.status == "unknown" and eff.risk_level == "L2"
    with pytest.raises(EffectConflictError):
        await EFFECTS.dispatch(h.effect_id)
    assert (await EFFECTS.get(h.effect_id)).status == "unknown"


async def test_reconcile_unknown_to_completed(fresh_db) -> None:
    rid = await _run()
    h = await _prepare(rid)
    await EFFECTS.dispatch(h.effect_id)
    await EFFECTS.mark_unknown(h.effect_id)
    assert await EFFECTS.reconcile(h.effect_id, status="completed", response_hash="r") is True
    eff = await EFFECTS.get(h.effect_id)
    assert eff.status == "completed" and eff.reconciled_at is not None
    # Now closed: a further dispatch is a no-op, not a retry.
    assert await EFFECTS.dispatch(h.effect_id) is False


async def test_reconcile_unknown_to_failed_then_policy_retry(fresh_db) -> None:
    rid = await _run()
    h = await _prepare(rid, retry_policy="idempotent")
    await EFFECTS.dispatch(h.effect_id)
    await EFFECTS.mark_unknown(h.effect_id)
    await EFFECTS.reconcile(h.effect_id, status="failed", error_code="E_TIMEOUT")
    # Only AFTER reconciliation may a policy-permitted retry dispatch again.
    assert await EFFECTS.dispatch(h.effect_id) is True
    eff = await EFFECTS.get(h.effect_id)
    assert eff.status == "dispatched" and eff.attempt == 2


async def test_failed_retry_policy_gates_dispatch(fresh_db) -> None:
    rid = await _run()
    never = await _prepare(rid, key="never", retry_policy="never")
    await EFFECTS.dispatch(never.effect_id)
    await EFFECTS.fail(never.effect_id, error_code="E")
    assert await EFFECTS.dispatch(never.effect_id) is False  # policy forbids
    assert (await EFFECTS.get(never.effect_id)).attempt == 1

    ok = await _prepare(rid, key="ok", retry_policy="conditional")
    await EFFECTS.dispatch(ok.effect_id)
    await EFFECTS.fail(ok.effect_id, error_code="E")
    assert await EFFECTS.dispatch(ok.effect_id) is True
    assert (await EFFECTS.get(ok.effect_id)).attempt == 2


async def test_non_retriable_error_code_blocks_policy_retry(fresh_db) -> None:
    """Error-taxonomy tightening (P1-2 / Ergalics P0-5): a KNOWN non-retriable
    failure (EDENIED) cannot be fixed by retrying, so dispatch blocks EVEN with an
    idempotent retry_policy. This only tightens — retry_policy + INV-09 still gate."""
    rid = await _run()
    h = await _prepare(rid, retry_policy="idempotent")
    await EFFECTS.dispatch(h.effect_id)
    await EFFECTS.fail(h.effect_id, error_code="EDENIED")
    assert await EFFECTS.dispatch(h.effect_id) is False  # taxonomy forbids
    assert (await EFFECTS.get(h.effect_id)).attempt == 1


async def test_retriable_error_code_allows_policy_retry(fresh_db) -> None:
    """A canonical transient code (ETIMEOUT) stays retriable under an idempotent
    policy — the taxonomy gate must not block legitimate transient retries."""
    rid = await _run()
    h = await _prepare(rid, retry_policy="idempotent")
    await EFFECTS.dispatch(h.effect_id)
    await EFFECTS.fail(h.effect_id, error_code="ETIMEOUT")
    assert await EFFECTS.dispatch(h.effect_id) is True
    assert (await EFFECTS.get(h.effect_id)).attempt == 2


async def test_legacy_error_code_retry_behavior_unchanged(fresh_db) -> None:
    """Regression pin: legacy codes (E_IO) are ABSENT from the canonical deny-list,
    so the additive gate leaves their existing retry behavior untouched."""
    rid = await _run()
    h = await _prepare(rid, retry_policy="idempotent")
    await EFFECTS.dispatch(h.effect_id)
    await EFFECTS.fail(h.effect_id, error_code="E_IO")
    assert await EFFECTS.dispatch(h.effect_id) is True
    assert (await EFFECTS.get(h.effect_id)).attempt == 2


async def test_non_retriable_code_still_respects_inv09(fresh_db) -> None:
    """The taxonomy gate sits AFTER the INV-09 unknown guard: an unknown effect
    raises EffectConflictError regardless of error_code (never blindly retried)."""
    rid = await _run()
    h = await _prepare(rid, retry_policy="idempotent")
    await EFFECTS.dispatch(h.effect_id)
    await EFFECTS.mark_unknown(h.effect_id)
    with pytest.raises(EffectConflictError):
        await EFFECTS.dispatch(h.effect_id)


async def test_reconcile_illegal_transition_raises(fresh_db) -> None:
    rid = await _run()
    h = await _prepare(rid)
    with pytest.raises(EffectConflictError):
        await EFFECTS.reconcile(h.effect_id, status="completed")  # prepared -> completed illegal
    await EFFECTS.dispatch(h.effect_id)
    await EFFECTS.complete(h.effect_id)
    with pytest.raises(EffectConflictError):
        await EFFECTS.reconcile(h.effect_id, status="completed")  # completed -> completed illegal


async def test_compensation_path(fresh_db) -> None:
    rid = await _run()
    h = await _prepare(rid)
    await EFFECTS.dispatch(h.effect_id)
    await EFFECTS.complete(h.effect_id)
    assert await EFFECTS.reconcile(h.effect_id, status="compensating") is True
    assert await EFFECTS.reconcile(h.effect_id, status="compensated") is True
    assert (await EFFECTS.get(h.effect_id)).status == "compensated"


async def test_dispatch_honors_fencing(fresh_db) -> None:
    rid = await _run()
    ga = await LEASES.acquire(run_id=rid, conv_id="c1", worker_id="A")
    gb = await LEASES.acquire(run_id=rid, conv_id="c1", worker_id="B")
    h = await _prepare(rid)
    with pytest.raises(StaleFencingError):
        await EFFECTS.dispatch(h.effect_id, fencing_token=ga.fencing_token)
    assert (await EFFECTS.get(h.effect_id)).status == "prepared"  # atomic rejection
    assert await EFFECTS.dispatch(h.effect_id, fencing_token=gb.fencing_token) is True


async def test_list_unknown_and_in_flight(fresh_db) -> None:
    rid = await _run()
    a = await _prepare(rid, key="a")
    b = await _prepare(rid, key="b")
    await EFFECTS.dispatch(a.effect_id)
    await EFFECTS.mark_unknown(a.effect_id)
    await EFFECTS.dispatch(b.effect_id)  # left in flight
    assert [e.id for e in await EFFECTS.list_unknown("c1")] == [a.effect_id]
    assert [e.id for e in await EFFECTS.list_in_flight("c1")] == [b.effect_id]


async def test_effect_events_emitted(fresh_db) -> None:
    rid = await _run()
    h = await _prepare(rid)
    await EFFECTS.dispatch(h.effect_id)
    await EFFECTS.complete(h.effect_id, response_hash="r")
    types = [e.event_type for e in await C.list_events(conv_id="c1")]
    assert "runtime.effect_prepared" in types
    assert "runtime.effect_dispatched" in types
    assert "runtime.effect_completed" in types