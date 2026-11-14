"""U3 recovery scanner tests (系统总体设计 §13.4-13.5, §23.4, INV-07/08/09).

Freeze the recovery decision contract: an expired lease is detected; ONLY a
committed checkpoint is a start point (INV-07); a hash mismatch, advanced deletion
epoch, unverifiable workspace or unreconcilable unknown Effect each fail closed
with an explicit reason (§13.5); unknown Effects are reconciled with evidence only
and NEVER auto-retried (INV-09); recovery fences out the dead worker with a higher
epoch (INV-08); and a per-Run failure never aborts the whole scan.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from polynoia.runtime import snapshots
from polynoia.runtime.checkpoints import CHECKPOINTS
from polynoia.runtime.coordinator import COORDINATOR as C
from polynoia.runtime.effects import EFFECTS
from polynoia.runtime.leases import LEASES
from polynoia.runtime.recovery import RECOVERY, RecoveryScanner
from polynoia.runtime.wait_states import WAITS
from polynoia.storage import db as db_module
from polynoia.storage.bootstrap import bootstrap_db
from polynoia.storage.db import Base, engine
from polynoia.storage.models import RuntimeCheckpointRow, RuntimeRunRow


@pytest.fixture
async def fresh_db():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await bootstrap_db()
    yield


def _future() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None) + timedelta(seconds=10)


async def _run(conv: str = "c1", lane: str = "t-root") -> str:
    return await C.create_root_run(conv_id=conv, root_turn_id=lane)


async def _expire(rid: str, conv: str = "c1", worker: str = "dead"):
    """Acquire a lease that is already expired (ttl 0) → an abandoned Run."""
    return await LEASES.acquire(run_id=rid, conv_id=conv, worker_id=worker, ttl_seconds=0)


async def _checkpoint(rid: str, conv: str = "c1", **kw) -> str:
    h = await CHECKPOINTS.prepare(run_id=rid, conv_id=conv, **kw)
    await CHECKPOINTS.commit(h.checkpoint_id)
    return h.checkpoint_id


async def _effect(rid: str, key: str = "k1", conv: str = "c1"):
    return await EFFECTS.prepare(
        run_id=rid,
        conv_id=conv,
        effect_kind="tool",
        target_system="mcp",
        operation="bash",
        idempotency_key=key,
    )


async def _get_run(rid: str) -> RuntimeRunRow:
    async with db_module.SessionLocal() as session:
        run = await session.get(RuntimeRunRow, rid)
        assert run is not None
        return run


async def _set_status(rid: str, status: str) -> None:
    async with db_module.SessionLocal() as session:
        run = await session.get(RuntimeRunRow, rid)
        run.status = status
        await session.commit()


async def _tamper_manifest(ckpt_id: str) -> None:
    async with db_module.SessionLocal() as session:
        row = await session.get(RuntimeCheckpointRow, ckpt_id)
        row.manifest_json = {**row.manifest_json, "git_head_sha": "tampered"}
        await session.commit()


async def test_scan_skips_when_disabled(fresh_db, monkeypatch) -> None:
    monkeypatch.setattr("polynoia.settings.settings.runtime_recovery_enabled", False)
    rid = await _run()
    await _checkpoint(rid)
    await _expire(rid)
    assert await RECOVERY.scan_once(now=_future()) == []


async def test_recover_with_committed_checkpoint(fresh_db) -> None:
    rid = await _run()
    ckpt = await _checkpoint(rid, git_head_sha="head")
    dead = await _expire(rid)
    decisions = await RECOVERY.scan_once(now=_future())
    assert len(decisions) == 1
    d = decisions[0]
    assert d.outcome == "recovered" and d.checkpoint_id == ckpt
    assert d.new_epoch == dead.epoch + 1  # higher epoch fences the dead worker
    assert (await _get_run(rid)).status == "running"
    types = [e.event_type for e in await C.list_events(conv_id="c1")]
    assert "runtime.run_recovering" in types
    assert "runtime.run_recovered" in types


async def test_recovery_fences_out_dead_worker(fresh_db) -> None:
    """INV-08: after recovery the dead worker's token can no longer commit."""
    rid = await _run()
    await _checkpoint(rid)
    dead = await _expire(rid)
    await RECOVERY.scan_once(now=_future())
    assert await LEASES.validate(run_id=rid, fencing_token=dead.fencing_token) is False
    lease = await LEASES.get(rid)
    assert lease.worker_id == "recovery-scanner" and lease.epoch == dead.epoch + 1


async def test_no_committed_checkpoint_unrecoverable(fresh_db) -> None:
    rid = await _run()
    await _expire(rid)
    d = (await RECOVERY.scan_once(now=_future()))[0]
    assert d.outcome == "unrecoverable" and d.reason == "no_committed_checkpoint"
    assert (await _get_run(rid)).status == "failed"
    types = [e.event_type for e in await C.list_events(conv_id="c1")]
    assert "runtime.run_unrecoverable" in types


async def test_preparing_checkpoint_not_recoverable(fresh_db) -> None:
    """INV-07: a preparing checkpoint is never a recovery start point."""
    rid = await _run()
    await CHECKPOINTS.prepare(run_id=rid, conv_id="c1")  # not committed
    await _expire(rid)
    d = (await RECOVERY.scan_once(now=_future()))[0]
    assert d.outcome == "unrecoverable" and d.reason == "no_committed_checkpoint"


async def test_checkpoint_hash_mismatch_unrecoverable(fresh_db) -> None:
    rid = await _run()
    ckpt = await _checkpoint(rid, git_head_sha="head")
    await _tamper_manifest(ckpt)
    await _expire(rid)
    d = (await RECOVERY.scan_once(now=_future()))[0]
    assert d.outcome == "unrecoverable" and d.reason == "checkpoint_hash_mismatch"


async def test_deletion_epoch_advanced_unrecoverable(fresh_db) -> None:
    async def _advanced(run, ckpt):
        return "99"

    scanner = RecoveryScanner(deletion_epoch=_advanced)
    rid = await _run()
    await _checkpoint(rid, deletion_epoch="1")
    await _expire(rid)
    d = (await scanner.scan_once(now=_future()))[0]
    assert d.outcome == "unrecoverable" and d.reason == "deletion_epoch_advanced"


async def test_unknown_effect_blocks_recovery(fresh_db) -> None:
    """INV-09 / §13.5: an unreconcilable unknown Effect fails recovery closed."""
    rid = await _run()
    await _checkpoint(rid)
    eff = await _effect(rid)
    await EFFECTS.dispatch(eff.effect_id)
    await EFFECTS.mark_unknown(eff.effect_id)
    await _expire(rid)
    d = (await RECOVERY.scan_once(now=_future()))[0]
    assert d.outcome == "unrecoverable" and d.reason == "unknown_effect"
    assert eff.effect_id in d.blocked_effects
    assert (await EFFECTS.get(eff.effect_id)).status == "unknown"  # never auto-resolved


async def test_dispatched_effect_marked_unknown_on_recovery(fresh_db) -> None:
    """§22.2 crash window: a dispatched Effect whose worker died becomes unknown."""
    rid = await _run()
    await _checkpoint(rid)
    eff = await _effect(rid)
    await EFFECTS.dispatch(eff.effect_id)  # left in flight when the worker died
    await _expire(rid)
    d = (await RECOVERY.scan_once(now=_future()))[0]
    assert d.outcome == "unrecoverable" and d.reason == "unknown_effect"
    assert (await EFFECTS.get(eff.effect_id)).status == "unknown"


async def test_reconciled_effect_allows_recovery(fresh_db) -> None:
    async def _resolve(effect):
        return "completed"  # evidence-backed reconciliation

    scanner = RecoveryScanner(reconcile_effect=_resolve)
    rid = await _run()
    await _checkpoint(rid)
    eff = await _effect(rid)
    await EFFECTS.dispatch(eff.effect_id)
    await EFFECTS.mark_unknown(eff.effect_id)
    await _expire(rid)
    d = (await scanner.scan_once(now=_future()))[0]
    assert d.outcome == "recovered"
    assert eff.effect_id in d.reconciled
    assert (await EFFECTS.get(eff.effect_id)).status == "completed"


async def test_reconcile_never_auto_retries(fresh_db) -> None:
    """INV-09: the scanner must not re-dispatch an unknown Effect to force recovery."""
    rid = await _run()
    await _checkpoint(rid)
    eff = await _effect(rid, key="retry")
    await EFFECTS.dispatch(eff.effect_id)
    await EFFECTS.mark_unknown(eff.effect_id)
    await _expire(rid)

    async def _forbidden_dispatch(*a, **k):
        raise AssertionError("scanner must never dispatch an unknown Effect")

    orig = EFFECTS.dispatch
    EFFECTS.dispatch = _forbidden_dispatch  # type: ignore[method-assign]
    try:
        d = (await RECOVERY.scan_once(now=_future()))[0]
    finally:
        EFFECTS.dispatch = orig  # type: ignore[method-assign]
    assert d.outcome == "unrecoverable"
    assert (await EFFECTS.get(eff.effect_id)).attempt == 1  # no retry happened


async def test_workspace_base_mismatch_unrecoverable(fresh_db) -> None:
    async def _base_moved(run, ckpt):
        raise snapshots.SnapshotBaseMismatchError("base moved")

    scanner = RecoveryScanner(verify_workspace=_base_moved)
    rid = await _run()
    await _checkpoint(rid)
    await _expire(rid)
    d = (await scanner.scan_once(now=_future()))[0]
    assert d.outcome == "unrecoverable" and d.reason == "workspace_base_mismatch"


async def test_workspace_integrity_unrecoverable(fresh_db) -> None:
    async def _tampered(run, ckpt):
        raise snapshots.SnapshotIntegrityError("manifest tampered")

    scanner = RecoveryScanner(verify_workspace=_tampered)
    rid = await _run()
    await _checkpoint(rid)
    await _expire(rid)
    d = (await scanner.scan_once(now=_future()))[0]
    assert d.outcome == "unrecoverable" and d.reason == "workspace_integrity"


async def test_workspace_missing_artifact_unrecoverable(fresh_db) -> None:
    async def _missing(run, ckpt):
        raise snapshots.SnapshotRestoreError("artifact missing")

    scanner = RecoveryScanner(verify_workspace=_missing)
    rid = await _run()
    await _checkpoint(rid)
    await _expire(rid)
    d = (await scanner.scan_once(now=_future()))[0]
    assert d.outcome == "unrecoverable"
    assert d.reason.startswith("workspace_unverifiable:")


async def test_terminal_run_skipped(fresh_db) -> None:
    rid = await _run()
    await _checkpoint(rid)
    await _set_status(rid, "completed")
    await _expire(rid)
    d = (await RECOVERY.scan_once(now=_future()))[0]
    assert d.outcome == "skipped" and d.reason == "run_terminal"
    assert (await _get_run(rid)).status == "completed"  # untouched


async def test_unknown_run_skipped(fresh_db) -> None:
    d = await RECOVERY.recover_run("run_missing")
    assert d.outcome == "skipped" and d.reason == "unknown_run"


async def test_resume_hook_invoked(fresh_db) -> None:
    calls: list[tuple[str, str, int]] = []

    async def _resume(run, ckpt, epoch):
        calls.append((run.id, ckpt.id, epoch))

    scanner = RecoveryScanner(resume=_resume)
    rid = await _run()
    ckpt = await _checkpoint(rid)
    await _expire(rid)
    d = (await scanner.scan_once(now=_future()))[0]
    assert d.outcome == "recovered"
    assert calls == [(rid, ckpt, d.new_epoch)]


async def test_recovery_preserves_pending_wait(fresh_db) -> None:
    """A Run blocked on a durable WaitState resumes into waiting, not running."""
    rid = await _run()
    await _checkpoint(rid)
    wid = await WAITS.create(
        run_id=rid,
        conv_id="c1",
        wait_kind="ask_user",
        source_object_type="ask_form",
        source_object_id="ask1",
    )
    await _expire(rid)
    d = (await RECOVERY.scan_once(now=_future()))[0]
    assert d.outcome == "recovered"
    assert (await _get_run(rid)).status == "waiting"  # not falsely running
    assert (await WAITS.get(wid)).status == "pending"  # the wait is untouched


async def test_recovered_run_not_rescanned_while_lease_fresh(fresh_db) -> None:
    rid = await _run()
    await _checkpoint(rid)
    await _expire(rid)
    first = await RECOVERY.scan_once(now=_future())
    assert first[0].outcome == "recovered"
    # The recovery lease is fresh, so a second scan finds nothing to recover.
    assert await RECOVERY.scan_once(now=_future()) == []
    recovered = [
        e for e in await C.list_events(conv_id="c1") if e.event_type == "runtime.run_recovered"
    ]
    assert len(recovered) == 1


async def test_scan_isolates_per_run_failure(fresh_db) -> None:
    rid_a = await _run(lane="t-a")
    rid_b = await _run(lane="t-b")
    await _checkpoint(rid_a)
    await _checkpoint(rid_b)
    await _expire(rid_a)
    await _expire(rid_b)

    async def _boom_one(run, ckpt):
        if run.id == rid_a:
            raise RuntimeError("unexpected scanner fault")

    scanner = RecoveryScanner(verify_workspace=_boom_one)
    decisions = {d.run_id: d for d in await scanner.scan_once(now=_future())}
    assert decisions[rid_a].outcome == "unrecoverable"
    assert decisions[rid_a].reason == "scanner_error"
    assert decisions[rid_b].outcome == "recovered"  # one bad Run never aborts the scan